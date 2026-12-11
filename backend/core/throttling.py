"""
Throttle classes used as DRF defaults (see backend/hardening_settings.py).

* Client identity always comes from ``backend.utils.get_client_ip`` so the
  throttle key and the IP recorded on view sessions / watermarks agree, and
  forwarding headers are only honoured from TRUSTED_PROXIES.
* Viewer content endpoints (page images, view-data, analytics beacons, Q&A)
  are throttled per viewer session and link ("viewer" scope) with a generous
  per-IP ceiling ("viewer_ip"), instead of the blanket per-IP "anon" rate, so
  several investors behind one office IP can read normally.
* Authentication-style endpoints get tight scoped rates selected by URL name,
  so no view needs its own ``throttle_classes``.
"""
import hashlib

from rest_framework.settings import api_settings
from rest_framework.throttling import ScopedRateThrottle, SimpleRateThrottle, UserRateThrottle

from backend.utils import get_client_ip
from core import login_protection


# Public, session-authorised viewer endpoints (url names from sharelinks/urls.py
# and the view-sessions router).
VIEWER_URL_NAMES = frozenset({
    'share-link-public-meta',
    'share-link-view-data',
    'share-link-qna-summary',
    'share-link-qna-threads',
    'share-link-qna-messages',
    'sharelink-page',
    'watermarked-page-render',
    'sharelink-content',
    'sharelink-file-download',
    'dataroom-folder-download',
    'dataroom-download-all',
    'record-page-view',
    'record-link-click',
    'viewsession-list',
    'viewsession-record-visit',
})

LOGIN_URL_NAMES = frozenset({'token_obtain_pair'})
REQUEST_ACCESS_URL_NAMES = frozenset({'share-link-request-access'})
ACCESS_CONFIRM_URL_NAMES = frozenset({'share-link-confirm-access'})


def url_name(request):
    match = getattr(request, 'resolver_match', None)
    return getattr(match, 'url_name', None) if match else None


def client_ident(request):
    return get_client_ip(request) or request.META.get('REMOTE_ADDR') or 'unknown'


def _hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:32]


class ClientIPMixin:
    def get_ident(self, request):
        return client_ident(request)


class _DynamicScopeThrottle(ClientIPMixin, SimpleRateThrottle):
    """SimpleRateThrottle whose scope (and rate) is chosen per request."""

    def __init__(self):
        # Rate is resolved in allow_request once the scope is known.
        self.rate = None
        self.num_requests = self.duration = None

    def select(self, request, view):
        """Return (scope, ident) or None to skip throttling."""
        raise NotImplementedError

    def allow_request(self, request, view):
        selected = self.select(request, view)
        if not selected:
            return True
        self.scope, ident = selected
        self.rate = api_settings.DEFAULT_THROTTLE_RATES.get(self.scope)
        if not self.rate:
            return True
        self.num_requests, self.duration = self.parse_rate(self.rate)
        self.key = self.cache_format % {'scope': self.scope, 'ident': ident}
        self.history = self.cache.get(self.key, [])
        self.now = self.timer()
        while self.history and self.history[-1] <= self.now - self.duration:
            self.history.pop()
        if len(self.history) >= self.num_requests:
            return self.throttle_failure()
        return self.throttle_success()

    def get_cache_key(self, request, view):  # pragma: no cover - not used
        return None


class AnonOrViewerRateThrottle(_DynamicScopeThrottle):
    """Per-session "viewer" rate on viewer endpoints, per-IP "anon" elsewhere."""

    def select(self, request, view):
        if request.user and request.user.is_authenticated:
            return None
        if url_name(request) in VIEWER_URL_NAMES:
            session_key = getattr(getattr(request, 'session', None), 'session_key', None)
            who = f'session:{session_key}' if session_key else f'ip:{client_ident(request)}'
            slug = (getattr(view, 'kwargs', None) or {}).get('slug', '')
            return 'viewer', f'{who}:{slug}'
        return 'anon', client_ident(request)


class ViewerIPRateThrottle(_DynamicScopeThrottle):
    """Per-IP ceiling for viewer endpoints (sessions are free to mint)."""

    def select(self, request, view):
        if request.user and request.user.is_authenticated:
            return None
        if url_name(request) in VIEWER_URL_NAMES:
            return 'viewer_ip', client_ident(request)
        return None


class LoginRateThrottle(_DynamicScopeThrottle):
    """Per-IP rate on token obtain plus per-account exponential backoff."""

    def select(self, request, view):
        if request.method != 'POST' or url_name(request) not in LOGIN_URL_NAMES:
            return None
        return 'login', client_ident(request)

    def allow_request(self, request, view):
        self._lock_wait = None
        if not super().allow_request(request, view):
            return False
        if request.method == 'POST' and url_name(request) in LOGIN_URL_NAMES:
            email = ''
            try:
                email = request.data.get('email') or request.data.get('username') or ''
            except Exception:
                email = ''
            remaining = login_protection.lockout_remaining(email)
            if remaining:
                self._lock_wait = remaining
                return False
        return True

    def wait(self):
        if self._lock_wait:
            return self._lock_wait
        return super().wait()


class SensitiveViewerActionThrottle(_DynamicScopeThrottle):
    """Tight per-IP-and-link rates on request-access and access confirmation."""

    def select(self, request, view):
        if request.method != 'POST':
            return None
        name = url_name(request)
        slug = (getattr(view, 'kwargs', None) or {}).get('slug', '')
        if name in REQUEST_ACCESS_URL_NAMES:
            return 'request_access', f'{client_ident(request)}:{slug}'
        if name in ACCESS_CONFIRM_URL_NAMES:
            return 'access_confirm', f'{client_ident(request)}:{slug}'
        return None


class RequestAccessEmailThrottle(_DynamicScopeThrottle):
    """Limits verification emails per link and address, whatever the source IP."""

    def select(self, request, view):
        if request.method != 'POST' or url_name(request) not in REQUEST_ACCESS_URL_NAMES:
            return None
        try:
            email = str(request.data.get('email') or '').strip().lower()
        except Exception:
            email = ''
        if not email:
            return None
        slug = (getattr(view, 'kwargs', None) or {}).get('slug', '')
        return 'request_access_email', f'{slug}:{_hash(email)}'


class ClientIPUserRateThrottle(ClientIPMixin, UserRateThrottle):
    """Per-user rate for signed-in users only (anonymous traffic is handled above)."""

    def get_cache_key(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return None
        return super().get_cache_key(request, view)


class ClientIPScopedRateThrottle(ClientIPMixin, ScopedRateThrottle):
    pass
