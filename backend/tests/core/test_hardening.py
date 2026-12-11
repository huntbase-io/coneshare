"""Tests for throttling, client-IP resolution, login backoff, API surface and
settings hardening (backend/hardening_settings.py, core/throttling.py,
core/login_protection.py)."""
import uuid
from io import StringIO

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.urls import clear_url_caches, resolve
from rest_framework import status
from rest_framework.settings import api_settings
from rest_framework.test import APIClient
from rest_framework.views import APIView

from backend import hardening_settings
from core import login_protection
from core.models import User
from sharelinks.models import ShareLink


pytestmark = pytest.mark.django_db

HARDENED_THROTTLES = [
    'core.throttling.AnonOrViewerRateThrottle',
    'core.throttling.ViewerIPRateThrottle',
    'core.throttling.LoginRateThrottle',
    'core.throttling.SensitiveViewerActionThrottle',
    'core.throttling.RequestAccessEmailThrottle',
    'core.throttling.ClientIPUserRateThrottle',
    'core.throttling.ClientIPScopedRateThrottle',
]


@pytest.fixture
def isolated_cache(settings):
    settings.CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': f'hardening-{uuid.uuid4()}',
        }
    }


@pytest.fixture
def throttles(isolated_cache, monkeypatch):
    """Re-enable the production throttle classes (conftest disables throttling)."""
    from django.utils.module_loading import import_string
    classes = [import_string(path) for path in HARDENED_THROTTLES]
    monkeypatch.setattr(APIView, 'throttle_classes', classes)
    rates = api_settings.DEFAULT_THROTTLE_RATES

    def set_rates(**values):
        for scope, rate in values.items():
            monkeypatch.setitem(rates, scope, rate)

    set_rates(**hardening_settings.DEFAULT_THROTTLE_RATES)
    return set_rates


def _client(ip):
    return APIClient(REMOTE_ADDR=ip)


class TestViewerThrottling:
    def test_five_viewers_behind_one_ip_can_read_thirty_pages(self, throttles, share_link):
        """One 30-page read is ~56 requests; five readers share an office IP."""
        throttles(anon='100/day')  # the per-IP anon rate no longer applies to viewers
        for _viewer in range(5):
            client = _client('198.51.100.10')
            session = client.session
            session['authorized_share_links'] = {str(share_link.id): {'email_verified': True}}
            session.save()
            for page in range(56):
                response = client.get(f'/api/v1/links/{share_link.slug}/page/1/')
                assert response.status_code != status.HTTP_429_TOO_MANY_REQUESTS, page

    def test_viewer_session_rate_applies_per_session(self, throttles, share_link):
        throttles(viewer='3/min')
        client = _client('198.51.100.11')
        session = client.session
        session['authorized_share_links'] = {str(share_link.id): {'email_verified': True}}
        session.save()
        codes = [client.get(f'/api/v1/links/{share_link.slug}/public-meta/').status_code for _ in range(4)]
        assert codes[:3] == [200, 200, 200]
        assert codes[3] == status.HTTP_429_TOO_MANY_REQUESTS

        other = _client('198.51.100.11')
        other_session = other.session
        other_session['x'] = 1
        other_session.save()
        assert other.get(f'/api/v1/links/{share_link.slug}/public-meta/').status_code == 200

    def test_per_ip_ceiling_for_viewer_endpoints(self, throttles, share_link):
        throttles(viewer_ip='2/hour')
        client = _client('198.51.100.12')
        codes = [client.get(f'/api/v1/links/{share_link.slug}/public-meta/').status_code for _ in range(3)]
        assert codes == [200, 200, 429]

    def test_spoofed_forwarded_for_from_untrusted_peer_does_not_reset_budget(self, throttles, share_link):
        throttles(viewer_ip='2/hour')
        client = _client('172.19.0.1')  # Docker gateway: not trusted by default
        codes = [
            client.get(f'/api/v1/links/{share_link.slug}/public-meta/',
                       HTTP_X_FORWARDED_FOR=f'203.0.113.{i}').status_code
            for i in range(3)
        ]
        assert codes == [200, 200, 429]

    def test_trusted_proxy_forwarded_for_identifies_client(self, throttles, share_link, settings):
        settings.TRUSTED_PROXIES = ['127.0.0.1', '::1', '172.19.0.10']
        throttles(viewer_ip='1/hour')
        client = _client('172.19.0.10')
        first = client.get(f'/api/v1/links/{share_link.slug}/public-meta/', HTTP_X_FORWARDED_FOR='203.0.113.1')
        second = client.get(f'/api/v1/links/{share_link.slug}/public-meta/', HTTP_X_FORWARDED_FOR='203.0.113.2')
        assert (first.status_code, second.status_code) == (200, 200)

    def test_viewer_endpoints_are_classified(self):
        from core.throttling import VIEWER_URL_NAMES
        for path in ('/api/v1/links/abc/page/1/', '/api/v1/links/abc/render-page/1/',
                     '/api/v1/links/abc/view-data/', '/api/v1/links/abc/content/',
                     '/api/v1/page-views/record/', '/api/v1/view-sessions/'):
            assert resolve(path).url_name in VIEWER_URL_NAMES, path


class TestSensitiveActionThrottling:
    def test_request_access_is_rate_limited_per_ip_and_link(self, throttles, share_link):
        throttles(request_access='2/hour', request_access_email='100/hour')
        share_link.requires_email = True
        share_link.save()
        client = _client('198.51.100.20')
        codes = [
            client.post(f'/api/v1/links/{share_link.slug}/request-access/',
                        {'email': f'v{i}@investor.example'}, format='json').status_code
            for i in range(3)
        ]
        assert codes == [200, 200, 429]

    def test_request_access_is_rate_limited_per_address_across_ips(self, throttles, share_link):
        throttles(request_access='100/hour', request_access_email='1/hour')
        share_link.requires_email = True
        share_link.save()
        first = _client('198.51.100.21').post(
            f'/api/v1/links/{share_link.slug}/request-access/', {'email': 'v@investor.example'}, format='json')
        second = _client('198.51.100.22').post(
            f'/api/v1/links/{share_link.slug}/request-access/', {'email': 'V@investor.example'}, format='json')
        assert (first.status_code, second.status_code) == (200, 429)

    def test_access_confirm_is_rate_limited(self, throttles, share_link):
        throttles(access_confirm='1/min')
        client = _client('198.51.100.23')
        url = f'/api/v1/links/{share_link.slug}/verify-access-token/confirm/'
        assert client.post(url, {'token': 'x'}, format='json').status_code != 429
        assert client.post(url, {'token': 'y'}, format='json').status_code == 429


class TestLoginProtection:
    @pytest.fixture
    def console_user(self, organization):
        return User.objects.create_user(
            username='ops@huntbase.example', email='ops@huntbase.example', password='correct-horse',
            organization=organization,
        )

    def _login(self, client, password, email='ops@huntbase.example'):
        return client.post('/api/v1/token/', {'email': email, 'password': password}, format='json')

    def test_token_endpoint_ip_rate(self, throttles, console_user):
        throttles(login='3/min')
        client = _client('198.51.100.30')
        codes = [self._login(client, 'wrong').status_code for _ in range(4)]
        assert codes == [401, 401, 401, 429]

    def test_account_backoff_after_failures_and_reset_on_success(self, throttles, console_user, settings):
        settings.LOGIN_LOCKOUT_THRESHOLD = 3
        settings.LOGIN_LOCKOUT_BASE_SECONDS = 30
        throttles(login='1000/min')
        attacker = _client('198.51.100.31')
        for _ in range(3):
            assert self._login(attacker, 'wrong').status_code == 401
        # Locked from any IP, even with the right password.
        locked = self._login(_client('198.51.100.32'), 'correct-horse')
        assert locked.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        assert 0 < int(locked['Retry-After']) <= 30

        # Break-glass command clears it.
        out = StringIO()
        call_command('clear_login_lockout', 'OPS@huntbase.example', stdout=out)
        assert 'Cleared' in out.getvalue()
        assert self._login(_client('198.51.100.32'), 'correct-horse').status_code == 200
        assert login_protection.lockout_remaining('ops@huntbase.example') == 0

    def test_backoff_doubles_and_is_capped(self, isolated_cache, settings):
        settings.LOGIN_LOCKOUT_THRESHOLD = 2
        settings.LOGIN_LOCKOUT_BASE_SECONDS = 10
        settings.LOGIN_LOCKOUT_MAX_SECONDS = 25
        login_protection.record_failure('a@x.example')
        assert login_protection.lockout_remaining('a@x.example') == 0
        login_protection.record_failure('a@x.example')
        assert 8 <= login_protection.lockout_remaining('a@x.example') <= 10
        login_protection.record_failure('a@x.example')
        assert 18 <= login_protection.lockout_remaining('a@x.example') <= 20
        login_protection.record_failure('a@x.example')
        assert 23 <= login_protection.lockout_remaining('a@x.example') <= 25

    def test_lockout_can_be_disabled(self, isolated_cache, settings):
        settings.LOGIN_LOCKOUT_ENABLED = False
        for _ in range(10):
            login_protection.record_failure('b@x.example')
        assert login_protection.lockout_remaining('b@x.example') == 0


class TestApiSurface:
    def _reload_urls(self):
        import importlib
        import backend.urls
        clear_url_caches()
        importlib.reload(backend.urls)

    def test_api_auth_routes_disabled_by_default(self, settings):
        settings.API_AUTH_ROUTES_ENABLED = False
        self._reload_urls()
        assert APIClient().get('/api-auth/login/').status_code == status.HTTP_404_NOT_FOUND

    def test_api_auth_routes_can_be_enabled(self, settings):
        settings.API_AUTH_ROUTES_ENABLED = True
        self._reload_urls()
        try:
            assert APIClient().get('/api-auth/login/').status_code == status.HTTP_200_OK
        finally:
            settings.API_AUTH_ROUTES_ENABLED = False
            self._reload_urls()

    def test_schema_requires_staff(self, user, admin_user):
        anonymous = APIClient().get('/api/schema/')
        assert anonymous.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)
        member = APIClient()
        member.force_authenticate(user=user)
        assert member.get('/api/schema/').status_code == status.HTTP_403_FORBIDDEN
        staff = User.objects.create_user(
            username='staff@x.example', email='staff@x.example', password='pw', is_staff=True,
            organization=user.organization,
        )
        staff_client = APIClient()
        staff_client.force_authenticate(user=staff)
        assert staff_client.get('/api/schema/').status_code == status.HTTP_200_OK

    def test_swagger_ui_not_routed_without_local_assets(self, settings):
        settings.API_SWAGGER_UI_ENABLED = True
        self._reload_urls()
        try:
            assert APIClient().get('/api/schema/swagger/').status_code == status.HTTP_404_NOT_FOUND
        finally:
            settings.API_SWAGGER_UI_ENABLED = False
            self._reload_urls()


class TestHardeningSettings:
    def _apply(self, monkeypatch, env, **base):
        for key in list(env):
            monkeypatch.setenv(key, env[key])
        g = {
            'DEBUG': False,
            'SECRET_KEY': 'a-real-random-key',
            'INTERNAL_API_TOKEN': 'a-real-random-token',
            'SITE_DOMAIN': 'https://data.example.com',
            'REST_FRAMEWORK': {'DEFAULT_THROTTLE_RATES': {'anon': '1000/day'}},
            'SPECTACULAR_SETTINGS': {},
        }
        g.update(base)
        hardening_settings.apply(g)
        return g

    def test_refuses_example_secrets_in_production(self, monkeypatch):
        with pytest.raises(ImproperlyConfigured, match='SECRET_KEY'):
            self._apply(monkeypatch, {}, SECRET_KEY='django-insecure-development-key-for-coneshare')
        with pytest.raises(ImproperlyConfigured, match='INTERNAL_API_TOKEN'):
            self._apply(monkeypatch, {}, INTERNAL_API_TOKEN='supersecrettoken')

    def test_example_secrets_only_warn_in_debug(self, monkeypatch, caplog):
        self._apply(monkeypatch, {}, DEBUG=True, SECRET_KEY='django-insecure-development-key-for-coneshare')
        assert 'INSECURE CONFIGURATION' in caplog.text

    def test_https_site_defaults(self, monkeypatch):
        for name in ('SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE', 'SECURE_HSTS_SECONDS',
                     'SESSION_COOKIE_AGE', 'SECURE_PROXY_SSL_HEADER', 'THROTTLE_RATE_ANON'):
            monkeypatch.delenv(name, raising=False)
        g = self._apply(monkeypatch, {})
        assert g['SESSION_COOKIE_SECURE'] is True
        assert g['CSRF_COOKIE_SECURE'] is True
        assert g['SECURE_HSTS_SECONDS'] == 31536000
        assert g['SECURE_HSTS_INCLUDE_SUBDOMAINS'] is False
        assert g['SESSION_COOKIE_AGE'] == 7 * 24 * 3600
        assert 'SECURE_PROXY_SSL_HEADER' not in g
        assert g['REST_FRAMEWORK']['DEFAULT_THROTTLE_RATES']['anon'] == '5000/day'
        assert g['REST_FRAMEWORK']['DEFAULT_THROTTLE_RATES']['viewer'] == '600/min'
        assert g['API_AUTH_ROUTES_ENABLED'] is False
        assert g['SPECTACULAR_SETTINGS']['SERVE_PERMISSIONS'] == ['rest_framework.permissions.IsAdminUser']
        assert g['SPECTACULAR_SETTINGS']['SWAGGER_UI_DIST'] == 'SIDECAR'

    def test_env_overrides(self, monkeypatch):
        g = self._apply(monkeypatch, {
            'SESSION_COOKIE_SECURE': 'false',
            'SECURE_HSTS_SECONDS': '600',
            'SECURE_HSTS_INCLUDE_SUBDOMAINS': 'true',
            'SECURE_PROXY_SSL_HEADER': 'HTTP_X_FORWARDED_PROTO,https',
            'SESSION_COOKIE_AGE': '3600',
            'THROTTLE_RATE_VIEWER': '50/min',
            'API_DOCS_PUBLIC': 'true',
        })
        assert g['SESSION_COOKIE_SECURE'] is False
        assert g['SECURE_HSTS_SECONDS'] == 600
        assert g['SECURE_HSTS_INCLUDE_SUBDOMAINS'] is True
        assert g['SECURE_PROXY_SSL_HEADER'] == ('HTTP_X_FORWARDED_PROTO', 'https')
        assert g['SESSION_COOKIE_AGE'] == 3600
        assert g['REST_FRAMEWORK']['DEFAULT_THROTTLE_RATES']['viewer'] == '50/min'
        assert 'SERVE_PERMISSIONS' not in g['SPECTACULAR_SETTINGS']

    def test_http_site_keeps_cookies_usable(self, monkeypatch):
        for name in ('SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE', 'SECURE_HSTS_SECONDS'):
            monkeypatch.delenv(name, raising=False)
        g = self._apply(monkeypatch, {}, SITE_DOMAIN='http://localhost:8080')
        assert g['SESSION_COOKIE_SECURE'] is False
        assert g['SECURE_HSTS_SECONDS'] == 0

    def test_default_trusted_proxies_are_loopback_only(self):
        from backend import settings as settings_module
        assert settings_module.DEFAULT_TRUSTED_PROXIES == '127.0.0.1,::1'

    def test_env_template_ships_no_vendor_sentry_dsn(self):
        import os
        path = os.path.join(os.path.dirname(__file__), '..', '..', '..', '.env.template')
        with open(path) as handle:
            content = handle.read()
        assert 'sentry.io' not in content
        assert '\nSENTRY_DSN=\n' in content


class TestGoogleSignInCompatibility:
    def test_google_routes_use_client_ip_scoped_throttle_not_login_lockout(self):
        from core.google_sso_views import GoogleSSOCallbackView, GoogleSSOExchangeView, GoogleSSOStartView
        from core.throttling import ClientIPScopedRateThrottle, LOGIN_URL_NAMES
        for view in (GoogleSSOStartView, GoogleSSOCallbackView, GoogleSSOExchangeView):
            assert view.throttle_classes == [ClientIPScopedRateThrottle]
            assert view.throttle_scope == 'google_sso'
        for path in ('/api/v1/auth/google/start/', '/api/v1/auth/google/callback/',
                     '/api/v1/auth/google/exchange/'):
            assert resolve(path).url_name not in LOGIN_URL_NAMES

    def test_google_sso_rate_is_configurable(self, monkeypatch):
        monkeypatch.setenv('THROTTLE_RATE_GOOGLE_SSO', '5/min')
        g = {'DEBUG': False, 'SECRET_KEY': 'k', 'INTERNAL_API_TOKEN': 't', 'SITE_DOMAIN': 'https://x',
             'REST_FRAMEWORK': {'DEFAULT_THROTTLE_RATES': {'google_sso': '30/min'}}, 'SPECTACULAR_SETTINGS': {}}
        hardening_settings.apply(g)
        assert g['REST_FRAMEWORK']['DEFAULT_THROTTLE_RATES']['google_sso'] == '5/min'
