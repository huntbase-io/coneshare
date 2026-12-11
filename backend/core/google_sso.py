"""
Sign in with Google for the team console.

Server-side OpenID Connect authorization-code flow with PKCE (S256), ``state``
and ``nonce``. Flow secrets live in the cache keyed by a random id that is only
ever stored in an HttpOnly cookie, so a callback can only complete in the
browser that started it, and only once.

After a successful callback the SPA receives its normal JWT pair through a
one-time hand-off: the callback stores a 60-second, single-use record in the
cache, sets its random id as an HttpOnly ``SameSite=Strict`` cookie and
redirects to ``/login/sso``; the SPA then POSTs to the exchange endpoint, which
returns the same ``{access, refresh}`` body as ``/api/v1/token/``. No token or
code ever appears in a URL.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

GOOGLE_ISSUERS = ('accounts.google.com', 'https://accounts.google.com')
GOOGLE_AUTHORIZATION_ENDPOINT = 'https://accounts.google.com/o/oauth2/v2/auth'
GOOGLE_TOKEN_ENDPOINT = 'https://oauth2.googleapis.com/token'
GOOGLE_JWKS_URI = 'https://www.googleapis.com/oauth2/v3/certs'

CALLBACK_PATH = '/api/v1/auth/google/callback/'
COOKIE_PATH = '/api/v1/auth/google/'
FLOW_COOKIE = 'cs_gsso_flow'
HANDOFF_COOKIE = 'cs_gsso_handoff'
FLOW_TTL_SECONDS = 600
HANDOFF_TTL_SECONDS = 60
SCOPES = 'openid email profile'
LOGIN_METHOD = 'google'


class SSOError(Exception):
    """A sign-in failure with a stable, user-facing error code."""

    def __init__(self, code: str, detail: str = ''):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SSOConfig:
    client_id: str
    client_secret: str
    allowed_domains: tuple[str, ...]
    auto_create_users: bool
    disable_password_login: bool
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    issuers: tuple[str, ...]
    test_provider: bool


def _override_values() -> dict[str, str]:
    return {
        'GOOGLE_SSO_ISSUER': getattr(settings, 'GOOGLE_SSO_ISSUER', '') or '',
        'GOOGLE_SSO_AUTHORIZATION_ENDPOINT': getattr(settings, 'GOOGLE_SSO_AUTHORIZATION_ENDPOINT', '') or '',
        'GOOGLE_SSO_TOKEN_ENDPOINT': getattr(settings, 'GOOGLE_SSO_TOKEN_ENDPOINT', '') or '',
        'GOOGLE_SSO_JWKS_URI': getattr(settings, 'GOOGLE_SSO_JWKS_URI', '') or '',
    }


def get_config() -> SSOConfig | None:
    """Return the active configuration, or None when the feature is off."""
    client_id = (getattr(settings, 'GOOGLE_SSO_CLIENT_ID', '') or '').strip()
    client_secret = (getattr(settings, 'GOOGLE_SSO_CLIENT_SECRET', '') or '').strip()
    domains = tuple(
        d.strip().lower() for d in (getattr(settings, 'GOOGLE_SSO_ALLOWED_DOMAINS', None) or []) if d and d.strip()
    )
    if not client_id or not client_secret or not domains:
        return None

    overrides = _override_values()
    use_test_provider = bool(getattr(settings, 'GOOGLE_SSO_ALLOW_TEST_PROVIDER', False))
    if any(overrides.values()) and not use_test_provider:
        # Overrides without the explicit opt-in are a misconfiguration: refuse
        # to run rather than silently trusting (or ignoring) another provider.
        return None
    if use_test_provider:
        issuer = overrides['GOOGLE_SSO_ISSUER']
        return SSOConfig(
            client_id=client_id,
            client_secret=client_secret,
            allowed_domains=domains,
            auto_create_users=bool(getattr(settings, 'GOOGLE_SSO_AUTO_CREATE_USERS', False)),
            disable_password_login=bool(getattr(settings, 'GOOGLE_SSO_DISABLE_PASSWORD_LOGIN', False)),
            authorization_endpoint=overrides['GOOGLE_SSO_AUTHORIZATION_ENDPOINT'] or GOOGLE_AUTHORIZATION_ENDPOINT,
            token_endpoint=overrides['GOOGLE_SSO_TOKEN_ENDPOINT'] or GOOGLE_TOKEN_ENDPOINT,
            jwks_uri=overrides['GOOGLE_SSO_JWKS_URI'] or GOOGLE_JWKS_URI,
            issuers=(issuer,) if issuer else GOOGLE_ISSUERS,
            test_provider=True,
        )
    return SSOConfig(
        client_id=client_id,
        client_secret=client_secret,
        allowed_domains=domains,
        auto_create_users=bool(getattr(settings, 'GOOGLE_SSO_AUTO_CREATE_USERS', False)),
        disable_password_login=bool(getattr(settings, 'GOOGLE_SSO_DISABLE_PASSWORD_LOGIN', False)),
        authorization_endpoint=GOOGLE_AUTHORIZATION_ENDPOINT,
        token_endpoint=GOOGLE_TOKEN_ENDPOINT,
        jwks_uri=GOOGLE_JWKS_URI,
        issuers=GOOGLE_ISSUERS,
        test_provider=False,
    )


def is_enabled() -> bool:
    return get_config() is not None


def password_login_disabled() -> bool:
    """Password login can only be disabled while Google sign-in is working config-wise."""
    config = get_config()
    return bool(config and config.disable_password_login)


def log_configuration_warnings() -> None:
    """Called once at startup: make misconfiguration and test overrides loud."""
    client_id = (getattr(settings, 'GOOGLE_SSO_CLIENT_ID', '') or '').strip()
    client_secret = (getattr(settings, 'GOOGLE_SSO_CLIENT_SECRET', '') or '').strip()
    domains = getattr(settings, 'GOOGLE_SSO_ALLOWED_DOMAINS', None) or []
    overrides = {k: v for k, v in _override_values().items() if v}
    allow_test = bool(getattr(settings, 'GOOGLE_SSO_ALLOW_TEST_PROVIDER', False))

    if (client_id or client_secret) and not (client_id and client_secret and domains):
        logger.error(
            "Google sign-in is DISABLED: GOOGLE_SSO_CLIENT_ID, GOOGLE_SSO_CLIENT_SECRET and "
            "GOOGLE_SSO_ALLOWED_DOMAINS must all be set."
        )
    if overrides and not allow_test:
        logger.error(
            "Google sign-in is DISABLED: provider overrides %s are set but "
            "GOOGLE_SSO_ALLOW_TEST_PROVIDER is not true. Remove the overrides in production.",
            sorted(overrides),
        )
    if allow_test and client_id:
        logger.warning(
            "!!! GOOGLE SIGN-IN IS USING A TEST IDENTITY PROVIDER (%s). "
            "NEVER ENABLE GOOGLE_SSO_ALLOW_TEST_PROVIDER IN PRODUCTION !!!",
            overrides or 'no overrides set',
        )
    if getattr(settings, 'GOOGLE_SSO_DISABLE_PASSWORD_LOGIN', False) and not is_enabled():
        logger.error(
            "GOOGLE_SSO_DISABLE_PASSWORD_LOGIN is set but Google sign-in is not configured; "
            "password login stays ENABLED to avoid a lock-out."
        )


def site_url(path: str) -> str:
    return f"{settings.SITE_DOMAIN.rstrip('/')}{path}"


def redirect_uri() -> str:
    """Built from SITE_DOMAIN, never from the request Host header."""
    return site_url(CALLBACK_PATH)


def cookie_secure() -> bool:
    return settings.SITE_DOMAIN.lower().startswith('https://')


def safe_next_path(raw: Any) -> str:
    """Accept only same-origin relative paths; anything else becomes '/'."""
    if not isinstance(raw, str) or not raw or len(raw) > 2048:
        return '/'
    if not raw.startswith('/') or raw.startswith('//') or '\\' in raw:
        return '/'
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in raw):
        return '/'
    parsed = urlparse(raw)
    if parsed.scheme or parsed.netloc:
        return '/'
    if parsed.path.startswith(('/login', '/api/')):
        return '/'
    return raw


def _key(kind: str, raw_id: str) -> str:
    digest = hashlib.sha256(raw_id.encode('utf-8')).hexdigest()
    return f"google_sso:{kind}:{digest}"


def _pop(kind: str, raw_id: str | None) -> dict | None:
    """Fetch and delete a cache record; only the caller whose delete wins gets it."""
    if not raw_id or not isinstance(raw_id, str) or len(raw_id) > 128:
        return None
    key = _key(kind, raw_id)
    value = cache.get(key)
    if value is None:
        return None
    if not cache.delete(key):
        return None
    return value


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode('ascii')).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')


def begin_flow(config: SSOConfig, next_path: str) -> tuple[str, str]:
    """Create flow secrets; return (flow cookie value, authorization URL)."""
    flow_id = secrets.token_urlsafe(32)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    cache.set(
        _key('flow', flow_id),
        {
            'state': state,
            'nonce': nonce,
            'code_verifier': verifier,
            'next': safe_next_path(next_path),
            'created': timezone.now().isoformat(),
        },
        timeout=FLOW_TTL_SECONDS,
    )
    params = {
        'client_id': config.client_id,
        'redirect_uri': redirect_uri(),
        'response_type': 'code',
        'scope': SCOPES,
        'state': state,
        'nonce': nonce,
        'code_challenge': _pkce_challenge(verifier),
        'code_challenge_method': 'S256',
        'prompt': 'select_account',
    }
    if len(config.allowed_domains) == 1:
        # Only a UI hint for Google's account chooser; enforced on the ID token.
        params['hd'] = config.allowed_domains[0]
    return flow_id, f"{config.authorization_endpoint}?{urlencode(params)}"


def consume_flow(flow_id: str | None, state: str | None) -> dict:
    """Single-use: the flow record is deleted even when the state does not match."""
    flow = _pop('flow', flow_id)
    if not flow:
        raise SSOError('bad_state', 'missing or expired sign-in session')
    if not isinstance(state, str) or not hmac.compare_digest(flow['state'], state):
        raise SSOError('bad_state', 'state mismatch')
    return flow


def http_post_form(url: str, data: dict[str, str]) -> dict:
    """POST a form and return JSON. Kept separate so tests can replace it."""
    response = httpx.post(url, data=data, headers={'Accept': 'application/json'}, timeout=10.0)
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200:
        raise SSOError('token_exchange_failed', f"token endpoint returned {response.status_code}: {payload.get('error')}")
    return payload


def exchange_code(config: SSOConfig, code: str, code_verifier: str) -> str:
    payload = http_post_form(
        config.token_endpoint,
        {
            'grant_type': 'authorization_code',
            'code': code,
            'redirect_uri': redirect_uri(),
            'client_id': config.client_id,
            'client_secret': config.client_secret,
            'code_verifier': code_verifier,
        },
    )
    id_token = payload.get('id_token')
    if not isinstance(id_token, str) or not id_token:
        raise SSOError('token_exchange_failed', 'no id_token in token response')
    return id_token


def verify_id_token(config: SSOConfig, raw_token: str, expected_nonce: str) -> dict:
    """Validate signature (provider JWKS), iss, aud, exp, nonce, email_verified and hd."""
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token as google_id_token

    try:
        claims = dict(
            google_id_token.verify_token(
                raw_token,
                google_requests.Request(),
                audience=config.client_id,
                certs_url=config.jwks_uri,
            )
        )
    except Exception as exc:  # signature, expiry, audience, malformed token, JWKS fetch
        raise SSOError('invalid_token', f"id token rejected: {exc.__class__.__name__}: {exc}")

    if claims.get('iss') not in config.issuers:
        raise SSOError('invalid_token', 'unexpected issuer')
    aud = claims.get('aud')
    if isinstance(aud, list):
        if config.client_id not in aud or (len(aud) > 1 and claims.get('azp') != config.client_id):
            raise SSOError('invalid_token', 'unexpected audience')
    elif aud != config.client_id:
        raise SSOError('invalid_token', 'unexpected audience')
    if 'azp' in claims and claims.get('azp') != config.client_id:
        raise SSOError('invalid_token', 'unexpected authorized party')
    exp = claims.get('exp')
    if not isinstance(exp, (int, float)) or exp < timezone.now().timestamp():
        raise SSOError('invalid_token', 'missing or expired exp')
    nonce = claims.get('nonce')
    if not isinstance(nonce, str) or not hmac.compare_digest(nonce, expected_nonce):
        raise SSOError('bad_nonce', 'nonce mismatch')
    if not isinstance(claims.get('sub'), str) or not claims['sub']:
        raise SSOError('invalid_token', 'missing sub')
    email = claims.get('email')
    if not isinstance(email, str) or '@' not in email:
        raise SSOError('email_unverified', 'no email in token')
    if claims.get('email_verified') is not True:
        raise SSOError('email_unverified', 'email not verified by provider')
    hd = claims.get('hd')
    if not isinstance(hd, str) or hd.strip().lower() not in config.allowed_domains:
        raise SSOError('domain_not_allowed', f"hosted domain {hd!r} not allowed")
    return claims


def resolve_user(config: SSOConfig, claims: dict):
    """Map verified claims to an active console user (optionally creating one)."""
    from core.models import ExternalIdentity

    User = get_user_model()
    email = claims['email'].strip()
    subject = claims['sub']

    matches = list(User.objects.filter(email__iexact=email)[:2])
    if len(matches) > 1:
        raise SSOError('account_conflict', 'multiple users share this email')
    if matches:
        user = matches[0]
    elif config.auto_create_users:
        try:
            with transaction.atomic():
                # Least-privileged team role; unusable password (Google-only).
                user = User.objects.create_user(
                    username=email.lower(),
                    email=email.lower(),
                    password=None,
                    name=(claims.get('name') or '')[:255],
                    role='member',
                )
            logger.info("Google sign-in auto-created console user %s", user.pk)
        except IntegrityError:
            existing = User.objects.filter(email__iexact=email).first()
            if existing is None:
                raise SSOError('account_conflict', 'could not create user')
            user = existing
    else:
        raise SSOError('user_not_found', 'no console user with this email')

    if not user.is_active:
        raise SSOError('user_inactive', 'user is inactive')

    with transaction.atomic():
        by_subject = ExternalIdentity.objects.select_for_update().filter(
            provider=ExternalIdentity.PROVIDER_GOOGLE, subject=subject
        ).first()
        if by_subject and by_subject.user_id != user.pk:
            raise SSOError('identity_mismatch', 'Google account bound to another user')
        by_user = ExternalIdentity.objects.select_for_update().filter(
            provider=ExternalIdentity.PROVIDER_GOOGLE, user=user
        ).first()
        if by_user and by_user.subject != subject:
            raise SSOError('identity_mismatch', 'user bound to another Google account')
        identity = by_user or by_subject
        if identity is None:
            try:
                ExternalIdentity.objects.create(
                    user=user,
                    provider=ExternalIdentity.PROVIDER_GOOGLE,
                    subject=subject,
                    email=email,
                    last_login_at=timezone.now(),
                )
            except IntegrityError:
                raise SSOError('identity_mismatch', 'concurrent identity binding')
        else:
            identity.email = email
            identity.last_login_at = timezone.now()
            identity.save(update_fields=['email', 'last_login_at', 'updated_at'])
    return user


def create_handoff(user, next_path: str) -> str:
    handoff_id = secrets.token_urlsafe(32)
    cache.set(
        _key('handoff', handoff_id),
        {'user_id': str(user.pk), 'next': safe_next_path(next_path)},
        timeout=HANDOFF_TTL_SECONDS,
    )
    return handoff_id


def consume_handoff(handoff_id: str | None) -> dict | None:
    return _pop('handoff', handoff_id)
