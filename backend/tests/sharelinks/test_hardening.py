"""Tests for the Huntbase hardening changes to share links (content endpoint,
safe link defaults, root-content visibility, Q&A privacy, watermark variables,
link duplication)."""
from datetime import datetime, timezone as dt_timezone
from unittest.mock import MagicMock, patch

import pytest
from django.test import RequestFactory, override_settings
from rest_framework import status

from datarooms.models import DataroomDocument, DataroomFolder
from documents.models import Document, DocumentVersion
from sharelinks.models import QnAThread, ShareLink, ShareLinkDataroomSetting, ViewSession
from sharelinks.views import _render_watermark_text


pytestmark = pytest.mark.django_db


def _authorize(client, link, email='viewer@example.com'):
    session = client.session
    links = session.get('authorized_share_links', {})
    links[str(link.id)] = {
        'password_verified': False,
        'email_verified': True,
        'viewer_email': email,
        'email_method': 'verified',
        'nda_accepted_version': 0,
    }
    session['authorized_share_links'] = links
    session.save()


def _spreadsheet_document(user, name='model.xlsx'):
    doc = Document.objects.create(
        name=name, type='spreadsheet', status='ready', created_by=user, organization=user.organization,
    )
    DocumentVersion.objects.create(
        document=doc, version_number=1, type='spreadsheet', is_primary=True, has_pages=False,
        storage_key='org/1/model_spreadsheet.json', original_storage_key='org/1/model.xlsx',
        render_status='ready',
    )
    return doc


def _markdown_document(user):
    doc = Document.objects.create(
        name='notes.md', type='markdown', status='ready', created_by=user, organization=user.organization,
    )
    DocumentVersion.objects.create(
        document=doc, version_number=1, is_primary=True, original_storage_key='org/1/notes.md',
        content_type='text/markdown', file_size=10, render_status='ready',
    )
    return doc


def _upstream(body):
    upstream = MagicMock()
    upstream.raise_for_status.return_value = None
    upstream.iter_content.return_value = iter([body])
    return upstream


class TestShareLinkContentEndpoint:
    """H1: spreadsheet/Markdown data needs the viewer session, like page images."""

    @override_settings(SITE_DOMAIN='http://test.coneshare.com')
    def test_view_data_returns_session_bound_url_not_bearer_url(self, public_client, user):
        doc = _spreadsheet_document(user)
        link = ShareLink.objects.create(
            document=doc, created_by=user, requires_email=True, requires_email_verification=True,
            allow_download=False,
        )
        _authorize(public_client, link)
        with patch('documents.fileserver.fileserver_client.generate_download_url') as bearer:
            response = public_client.get(f'/api/v1/links/{link.slug}/view-data/')
        assert response.status_code == status.HTTP_200_OK
        assert response.json()['spreadsheet_preview_url'] == (
            f'http://test.coneshare.com/api/v1/links/{link.slug}/content/'
        )
        bearer.assert_not_called()

    def test_content_without_session_is_refused(self, public_client, user):
        doc = _spreadsheet_document(user)
        link = ShareLink.objects.create(document=doc, created_by=user, requires_email=True, allow_download=False)
        with patch('sharelinks.views.requests.get') as upstream_get:
            response = public_client.get(f'/api/v1/links/{link.slug}/content/')
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        upstream_get.assert_not_called()

    @patch('sharelinks.views.fileserver_client.generate_download_url', return_value='http://core/files/download/t')
    @patch('sharelinks.views.requests.get')
    def test_content_served_to_authorized_session_without_caching(self, upstream_get, _gen, public_client, user):
        upstream_get.return_value = _upstream(b'{"sheets": []}')
        doc = _spreadsheet_document(user)
        link = ShareLink.objects.create(document=doc, created_by=user, requires_email=True, allow_download=False)
        _authorize(public_client, link)

        response = public_client.get(f'/api/v1/links/{link.slug}/content/')

        assert response.status_code == status.HTTP_200_OK
        assert b''.join(response.streaming_content) == b'{"sheets": []}'
        assert response['Content-Type'] == 'application/json'
        assert 'no-store' in response['Cache-Control']
        assert 'private' in response['Cache-Control']
        _gen.assert_called_once_with('org/1/model_spreadsheet.json', is_internal=True)

    @patch('sharelinks.views.fileserver_client.generate_download_url', return_value='http://core/files/download/t')
    @patch('sharelinks.views.requests.get')
    def test_markdown_source_served_as_markdown(self, upstream_get, _gen, public_client, user):
        upstream_get.return_value = _upstream(b'# Hello')
        doc = _markdown_document(user)
        link = ShareLink.objects.create(document=doc, created_by=user, requires_email=True)
        _authorize(public_client, link)

        response = public_client.get(f'/api/v1/links/{link.slug}/content/')

        assert response.status_code == status.HTTP_200_OK
        assert response['Content-Type'].startswith('text/markdown')
        _gen.assert_called_once_with('org/1/notes.md', is_internal=True)

    @patch('sharelinks.views.requests.get')
    def test_content_refused_after_link_deactivated(self, upstream_get, public_client, user):
        doc = _spreadsheet_document(user)
        link = ShareLink.objects.create(document=doc, created_by=user, requires_email=True)
        _authorize(public_client, link)
        link.is_active = False
        link.save(update_fields=['is_active'])

        response = public_client.get(f'/api/v1/links/{link.slug}/content/')

        assert response.status_code == status.HTTP_404_NOT_FOUND
        upstream_get.assert_not_called()

    @patch('sharelinks.views.requests.get')
    def test_content_refused_when_email_removed_from_allow_list(self, upstream_get, public_client, user):
        doc = _spreadsheet_document(user)
        link = ShareLink.objects.create(
            document=doc, created_by=user, requires_email=True, requires_email_verification=True,
            audience_mode=ShareLink.AUDIENCE_ALLOWLIST, audience_emails=['viewer@example.com'],
        )
        _authorize(public_client, link)
        link.audience_emails = ['someone-else@example.com']
        link.save(update_fields=['audience_emails'])

        response = public_client.get(f'/api/v1/links/{link.slug}/content/')

        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        upstream_get.assert_not_called()

    @patch('sharelinks.views.requests.get')
    def test_content_refused_for_hidden_room_document(self, upstream_get, public_client, user, dataroom):
        doc = _spreadsheet_document(user)
        ddoc = DataroomDocument.objects.create(dataroom=dataroom, document=doc)
        link = ShareLink.objects.create(dataroom=dataroom, created_by=user, requires_email=True)
        ShareLinkDataroomSetting.objects.filter(share_link=link, dataroom_document=ddoc).update(is_visible=False)
        _authorize(public_client, link)

        response = public_client.get(f'/api/v1/links/{link.slug}/content/?dataroom_document_id={ddoc.id}')

        assert response.status_code == status.HTTP_403_FORBIDDEN
        upstream_get.assert_not_called()

    def test_content_not_available_for_paged_documents(self, public_client, share_link):
        _authorize(public_client, share_link)
        response = public_client.get(f'/api/v1/links/{share_link.slug}/content/')
        assert response.status_code == status.HTTP_404_NOT_FOUND


class TestSafeLinkDefaults:
    def test_new_link_defaults_to_verified_email_no_download_no_qna(self, api_client, document):
        response = api_client.post(
            '/api/v1/share-links/', {'document': str(document.id), 'name': 'Investor'}, format='json',
        )
        assert response.status_code == status.HTTP_201_CREATED
        link = ShareLink.objects.get(id=response.data['id'])
        assert link.requires_email is True
        assert link.requires_email_verification is True
        assert link.allow_download is False
        assert link.enable_qna is False

    def test_explicit_values_are_kept(self, api_client, document):
        response = api_client.post(
            '/api/v1/share-links/',
            {
                'document': str(document.id), 'name': 'Open', 'requires_email': False,
                'allow_download': True, 'enable_qna': True,
            },
            format='json',
        )
        assert response.status_code == status.HTTP_201_CREATED
        link = ShareLink.objects.get(id=response.data['id'])
        assert link.requires_email is False
        assert link.requires_email_verification is False
        assert link.allow_download is True
        assert link.enable_qna is True


class TestNewRootContentVisibility:
    def _visible(self, link, **target):
        return ShareLinkDataroomSetting.objects.get(share_link=link, **target).is_visible

    def test_root_content_hidden_on_restricted_links_only(self, dataroom, user, organization):
        existing = DataroomFolder.objects.create(dataroom=dataroom, name='03 Financials')
        restricted = ShareLink.objects.create(dataroom=dataroom, created_by=user, name='First look')
        open_link = ShareLink.objects.create(dataroom=dataroom, created_by=user, name='Closing')
        ShareLinkDataroomSetting.objects.filter(share_link=restricted, dataroom_folder=existing).update(is_visible=False)

        new_folder = DataroomFolder.objects.create(dataroom=dataroom, name='05 Closing docs')
        doc = Document.objects.create(name='SPA.pdf', organization=organization, created_by=user, status='ready')
        root_doc = DataroomDocument.objects.create(dataroom=dataroom, document=doc)
        nested_doc = DataroomDocument.objects.create(
            dataroom=dataroom, folder=new_folder,
            document=Document.objects.create(name='Disclosure.pdf', organization=organization,
                                             created_by=user, status='ready'),
        )

        assert self._visible(restricted, dataroom_folder=new_folder) is False
        assert self._visible(restricted, dataroom_document=root_doc) is False
        assert self._visible(restricted, dataroom_document=nested_doc) is False
        assert self._visible(open_link, dataroom_folder=new_folder) is True
        assert self._visible(open_link, dataroom_document=root_doc) is True
        assert self._visible(open_link, dataroom_document=nested_doc) is True

    def test_content_in_visible_folder_still_inherits_visibility(self, dataroom, user, organization):
        shown = DataroomFolder.objects.create(dataroom=dataroom, name='00 Start here')
        hidden = DataroomFolder.objects.create(dataroom=dataroom, name='04 Legal')
        link = ShareLink.objects.create(dataroom=dataroom, created_by=user)
        ShareLinkDataroomSetting.objects.filter(share_link=link, dataroom_folder=hidden).update(is_visible=False)

        doc = Document.objects.create(name='Deck.pdf', organization=organization, created_by=user, status='ready')
        ddoc = DataroomDocument.objects.create(dataroom=dataroom, document=doc, folder=shown)

        assert self._visible(link, dataroom_document=ddoc) is True

    def test_api_created_root_folder_hidden_on_restricted_link(self, api_client, dataroom, user):
        existing = DataroomFolder.objects.create(dataroom=dataroom, name='Secret')
        link = ShareLink.objects.create(dataroom=dataroom, created_by=user)
        ShareLinkDataroomSetting.objects.filter(share_link=link, dataroom_folder=existing).update(is_visible=False)

        response = api_client.post(
            '/api/v1/dataroom-folders/', {'name': 'Added later', 'dataroom': str(dataroom.id)}, format='json',
        )
        assert response.status_code == status.HTTP_201_CREATED, response.data
        folder = DataroomFolder.objects.get(dataroom=dataroom, name='Added later')
        assert self._visible(link, dataroom_folder=folder) is False


class TestQnAPrivacy:
    def _thread(self, client, link, view_session, subject):
        response = client.post(
            f'/api/v1/links/{link.slug}/qna-threads/',
            {'view_session_id': str(view_session.id), 'subject': subject, 'body': 'Question body'},
            format='json',
        )
        assert response.status_code == status.HTTP_201_CREATED
        return response.data['id']

    def test_second_viewer_cannot_see_first_viewers_threads(self, public_client, share_link):
        share_link.requires_email = True
        share_link.enable_qna = True
        share_link.save()
        first = ViewSession.objects.create(share_link=share_link, viewer_email='first@investor.example')
        second = ViewSession.objects.create(share_link=share_link, viewer_email='second@investor.example')

        from rest_framework.test import APIClient
        first_client, second_client = APIClient(), APIClient()
        _authorize(first_client, share_link, 'first@investor.example')
        _authorize(second_client, share_link, 'second@investor.example')
        thread_id = self._thread(first_client, share_link, first, 'Cap table question')

        listing = second_client.get(f'/api/v1/links/{share_link.slug}/qna-threads/?view_session_id={second.id}')
        assert listing.status_code == status.HTTP_200_OK
        assert listing.data == []

        summary = second_client.get(f'/api/v1/links/{share_link.slug}/qna-summary/?view_session_id={second.id}')
        assert summary.data['thread_count'] == 0

        messages = second_client.get(
            f'/api/v1/links/{share_link.slug}/qna-threads/{thread_id}/messages/?view_session_id={second.id}'
        )
        assert messages.status_code == status.HTTP_404_NOT_FOUND

        reply = second_client.post(
            f'/api/v1/links/{share_link.slug}/qna-threads/{thread_id}/messages/',
            {'view_session_id': str(second.id), 'body': 'me too'}, format='json',
        )
        assert reply.status_code == status.HTTP_404_NOT_FOUND

        own = first_client.get(f'/api/v1/links/{share_link.slug}/qna-threads/?view_session_id={first.id}')
        assert [t['id'] for t in own.data] == [thread_id]

    def test_viewer_sees_own_threads_from_an_earlier_session(self, public_client, share_link):
        share_link.requires_email = True
        share_link.enable_qna = True
        share_link.save()
        earlier = ViewSession.objects.create(share_link=share_link, viewer_email='first@investor.example')
        later = ViewSession.objects.create(share_link=share_link, viewer_email='First@Investor.example')
        _authorize(public_client, share_link, 'first@investor.example')
        thread_id = self._thread(public_client, share_link, earlier, 'Earlier question')

        listing = public_client.get(f'/api/v1/links/{share_link.slug}/qna-threads/?view_session_id={later.id}')
        assert [t['id'] for t in listing.data] == [thread_id]

    def test_anonymous_sessions_are_isolated(self, public_client, share_link):
        share_link.enable_qna = True
        share_link.save()
        mine = ViewSession.objects.create(share_link=share_link)
        other = ViewSession.objects.create(share_link=share_link)
        self._thread(public_client, share_link, mine, 'Anonymous question')
        listing = public_client.get(f'/api/v1/links/{share_link.slug}/qna-threads/?view_session_id={other.id}')
        assert listing.data == []
        assert QnAThread.objects.count() == 1


class TestWatermarkVariables:
    def test_date_and_time_rendered_in_utc(self):
        request = RequestFactory().get('/', REMOTE_ADDR='198.51.100.7')
        now = datetime(2026, 12, 11, 23, 5, tzinfo=dt_timezone.utc)
        text = _render_watermark_text('{{email}} · {{date}} {{time}} {{ip-address}}', request,
                                      viewer_email='v@investor.example', now=now)
        assert text == 'v@investor.example · 2026-12-11 23:05 UTC 198.51.100.7'

    def test_unknown_braces_left_alone(self):
        request = RequestFactory().get('/', REMOTE_ADDR='198.51.100.7')
        assert _render_watermark_text('{{other}}', request) == '{{other}}'

    @patch('sharelinks.views.requests.get')
    @patch('sharelinks.views.fileserver_client.generate_download_url', return_value='http://core/x')
    def test_date_burned_into_rendered_page(self, _gen, upstream_get, public_client, share_link_with_watermark):
        from documents.models import DocumentPage
        from io import BytesIO
        from PIL import Image

        buffer = BytesIO()
        Image.new('RGB', (200, 100), 'white').save(buffer, format='PNG')
        upstream_get.return_value = MagicMock(content=buffer.getvalue(), raise_for_status=lambda: None)
        version = share_link_with_watermark.document.versions.get(is_primary=True)
        version.has_pages = True
        version.num_pages = 1
        version.save()
        DocumentPage.objects.create(document_version=version, page_number=1, storage_key='pages/p1.png')
        share_link_with_watermark.watermark_text = '{{email}} {{date}}'
        share_link_with_watermark.save()
        _authorize(public_client, share_link_with_watermark)

        with patch('sharelinks.views._apply_watermark_to_image', side_effect=lambda img, text: img) as apply:
            response = public_client.get(f'/api/v1/links/{share_link_with_watermark.slug}/render-page/1/')

        assert response.status_code == status.HTTP_200_OK
        rendered = apply.call_args[0][1]
        today = datetime.now(dt_timezone.utc).strftime('%Y-%m-%d')
        assert rendered == f'viewer@example.com {today}'
        assert response['Cache-Control'].startswith('private')


class TestDuplicateLink:
    def test_duplicate_room_link_copies_settings_and_visibility_map(self, api_client, dataroom, user, organization):
        folder = DataroomFolder.objects.create(dataroom=dataroom, name='03 Financials')
        doc = Document.objects.create(name='Deck.pdf', organization=organization, created_by=user, status='ready')
        ddoc = DataroomDocument.objects.create(dataroom=dataroom, document=doc)
        source = ShareLink.objects.create(
            dataroom=dataroom, created_by=user, name='First look', requires_email=True,
            requires_email_verification=True, audience_mode=ShareLink.AUDIENCE_ALLOWLIST,
            audience_emails=['*@fund.example'], allow_download=False, enable_watermark=True,
            watermark_text='{{email}} {{date}}', password='s3cret', require_nda=True, nda_text='Be nice',
        )
        ShareLinkDataroomSetting.objects.filter(share_link=source, dataroom_folder=folder).update(
            is_visible=False)
        ShareLinkDataroomSetting.objects.filter(share_link=source, dataroom_document=ddoc).update(
            allow_download=True, enable_watermark=False)

        response = api_client.post(f'/api/v1/share-links/{source.id}/duplicate/', {}, format='json')

        assert response.status_code == status.HTTP_201_CREATED
        copy = ShareLink.objects.get(id=response.data['id'])
        assert copy.id != source.id and copy.slug != source.slug
        assert copy.name == 'First look (copy)'
        assert copy.created_by == user
        for field in ('requires_email', 'requires_email_verification', 'audience_mode', 'audience_emails',
                      'allow_download', 'enable_watermark', 'watermark_text', 'password', 'require_nda',
                      'nda_text', 'enable_qna'):
            assert getattr(copy, field) == getattr(source, field), field
        folder_row = ShareLinkDataroomSetting.objects.get(share_link=copy, dataroom_folder=folder)
        doc_row = ShareLinkDataroomSetting.objects.get(share_link=copy, dataroom_document=ddoc)
        assert folder_row.is_visible is False
        assert doc_row.allow_download is True and doc_row.enable_watermark is False
        assert ShareLinkDataroomSetting.objects.filter(share_link=copy).count() == 2
        assert copy.view_sessions.count() == 0

    def test_duplicate_with_custom_name(self, api_client, share_link):
        response = api_client.post(f'/api/v1/share-links/{share_link.id}/duplicate/', {'name': 'Fund B'},
                                   format='json')
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data['name'] == 'Fund B'
        assert response.data['document'] == share_link.document_id

    def test_other_member_cannot_duplicate(self, share_link, user2):
        from rest_framework.test import APIClient
        client = APIClient()
        client.force_authenticate(user=user2)
        response = client.post(f'/api/v1/share-links/{share_link.id}/duplicate/', {}, format='json')
        assert response.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND)
        assert ShareLink.objects.count() == 1
