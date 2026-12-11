"""
Environment-driven security settings applied on top of ``backend/settings.py``.

Kept in a separate module so the main settings file only needs a two-line hook
(see the end of settings.py). Every value can be overridden from the
environment; the defaults are the safe production choice.
"""
import logging
import os

from django.core.exceptions import ImproperlyConfigured


logger = logging.getLogger(__name__)

# Values shipped in .env.template / docs. Running with them outside DEBUG means
# anybody who has read the repository can forge sessions, JWTs and file tokens.
KNOWN_EXAMPLE_SECRET_KEYS = {
    'django-insecure-development-key-for-coneshare',
    'your-secret-key',
    'changeme',
}
KNOWN_EXAMPLE_INTERNAL_API_TOKENS = {
    'supersecrettoken',
    'your-internal-api-token',
    'changeme',
}

_TRUE = ('true', '1', 't', 'yes', 'on')


def env_flag(name, default=False):
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return default
    return raw.strip().lower() in _TRUE


def env_int(name, default):
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ImproperlyConfigured(f'{name} must be an integer, got {raw!r}')


def env_str(name, default):
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return default
    return raw.strip()


def check_example_secrets(secret_key, internal_api_token, debug):
    """Refuse to start in production with secrets copied from the example env."""
    problems = []
    if secret_key in KNOWN_EXAMPLE_SECRET_KEYS or (secret_key or '').startswith('django-insecure-'):
        problems.append('SECRET_KEY')
    if internal_api_token in KNOWN_EXAMPLE_INTERNAL_API_TOKENS:
        problems.append('INTERNAL_API_TOKEN')
    if not problems:
        return
    message = (
        f"{', '.join(problems)} still set to the example value from .env.template. "
        "Generate new random values (e.g. `openssl rand -base64 48`) before running in production."
    )
    if debug:
        logger.warning('INSECURE CONFIGURATION: %s', message)
        return
    raise ImproperlyConfigured(message)


# Default DRF throttle rates. Viewer content endpoints use the per-session
# "viewer" scope instead of the per-IP "anon" scope (see core/throttling.py).
DEFAULT_THROTTLE_RATES = {
    'anon': '5000/day',
    'user': '200/min',
    'viewer': '600/min',
    'viewer_ip': '3000/hour',
    'login': '10/min',
    'password_verify': '5/min',
    'request_access': '20/hour',
    'request_access_email': '5/hour',
    'access_confirm': '10/min',
    'google_sso': '30/min',
}

def apply(g):
    """Apply hardening settings to the settings module globals ``g``."""
    debug = g.get('DEBUG', False)
    check_example_secrets(g.get('SECRET_KEY'), g.get('INTERNAL_API_TOKEN'), debug)

    site_is_https = str(g.get('SITE_DOMAIN', '')).startswith('https://')

    # --- Throttling --------------------------------------------------------
    rest_framework = g['REST_FRAMEWORK']
    rest_framework['DEFAULT_THROTTLE_CLASSES'] = [
        'core.throttling.AnonOrViewerRateThrottle',
        'core.throttling.ViewerIPRateThrottle',
        'core.throttling.LoginRateThrottle',
        'core.throttling.SensitiveViewerActionThrottle',
        'core.throttling.RequestAccessEmailThrottle',
        'core.throttling.ClientIPUserRateThrottle',
        'core.throttling.ClientIPScopedRateThrottle',
    ]
    rates = rest_framework.setdefault('DEFAULT_THROTTLE_RATES', {})
    for scope, default in DEFAULT_THROTTLE_RATES.items():
        rates[scope] = env_str(f'THROTTLE_RATE_{scope.upper()}', default)

    # Per-account login backoff (core/login_protection.py).
    g['LOGIN_LOCKOUT_ENABLED'] = env_flag('LOGIN_LOCKOUT_ENABLED', True)
    g['LOGIN_LOCKOUT_THRESHOLD'] = env_int('LOGIN_LOCKOUT_THRESHOLD', 5)
    g['LOGIN_LOCKOUT_BASE_SECONDS'] = env_int('LOGIN_LOCKOUT_BASE_SECONDS', 30)
    g['LOGIN_LOCKOUT_MAX_SECONDS'] = env_int('LOGIN_LOCKOUT_MAX_SECONDS', 900)
    g['LOGIN_LOCKOUT_WINDOW_SECONDS'] = env_int('LOGIN_LOCKOUT_WINDOW_SECONDS', 3600)

    # request-access answers the same way for allowed and refused addresses on
    # links that require verification, so the allow-list cannot be enumerated.
    g['SHARE_LINK_UNIFORM_ACCESS_RESPONSE'] = env_flag('SHARE_LINK_UNIFORM_ACCESS_RESPONSE', True)

    # Lifetime of file-server URLs handed out by share-link endpoints
    # (page-image redirects, downloads). Link state is re-checked by the
    # session-bound endpoint before each URL is issued.
    g['SHARE_LINK_FILE_URL_TTL_SECONDS'] = env_int('SHARE_LINK_FILE_URL_TTL_SECONDS', 60)

    # --- API surface ---------------------------------------------------------
    g['API_AUTH_ROUTES_ENABLED'] = env_flag('API_AUTH_ROUTES_ENABLED', False)
    g['API_DOCS_PUBLIC'] = env_flag('API_DOCS_PUBLIC', False)
    g['API_SWAGGER_UI_ENABLED'] = env_flag('API_SWAGGER_UI_ENABLED', False)
    spectacular = g.setdefault('SPECTACULAR_SETTINGS', {})
    if not g['API_DOCS_PUBLIC']:
        spectacular['SERVE_PERMISSIONS'] = ['rest_framework.permissions.IsAdminUser']
    # Never load Swagger UI from a CDN: only the bundled sidecar assets.
    spectacular['SWAGGER_UI_DIST'] = 'SIDECAR'
    spectacular['SWAGGER_UI_FAVICON_HREF'] = 'SIDECAR'
    spectacular['REDOC_DIST'] = 'SIDECAR'

    # --- Cookies, HTTPS, sessions ---------------------------------------------
    g['SESSION_COOKIE_SECURE'] = env_flag('SESSION_COOKIE_SECURE', site_is_https)
    g['CSRF_COOKIE_SECURE'] = env_flag('CSRF_COOKIE_SECURE', site_is_https)
    g['SESSION_COOKIE_AGE'] = env_int('SESSION_COOKIE_AGE', 7 * 24 * 3600)
    g['SECURE_HSTS_SECONDS'] = env_int('SECURE_HSTS_SECONDS', 31536000 if site_is_https else 0)
    g['SECURE_HSTS_INCLUDE_SUBDOMAINS'] = env_flag('SECURE_HSTS_INCLUDE_SUBDOMAINS', False)
    g['SECURE_HSTS_PRELOAD'] = env_flag('SECURE_HSTS_PRELOAD', False)
    proxy_ssl_header = env_str('SECURE_PROXY_SSL_HEADER', '')
    if proxy_ssl_header:
        try:
            header, value = [part.strip() for part in proxy_ssl_header.split(',', 1)]
        except ValueError:
            raise ImproperlyConfigured(
                'SECURE_PROXY_SSL_HEADER must look like "HTTP_X_FORWARDED_PROTO,https"'
            )
        g['SECURE_PROXY_SSL_HEADER'] = (header, value)
    g['SECURE_CONTENT_TYPE_NOSNIFF'] = True
    g['SECURE_REFERRER_POLICY'] = 'strict-origin-when-cross-origin'
    # Content-Security-Policy and HSTS for the SPA, API and file service are sent
    # by the bundled nginx (docker.dist/build/entrypoint.py, CONTENT_SECURITY_POLICY).


def swagger_ui_available():
    """Swagger UI is served only when enabled and its assets are bundled locally."""
    from django.conf import settings
    if not getattr(settings, 'API_SWAGGER_UI_ENABLED', False):
        return False
    try:
        import drf_spectacular_sidecar  # noqa: F401
    except ImportError:
        logger.warning('API_SWAGGER_UI_ENABLED is set but drf-spectacular-sidecar is not installed; '
                       'Swagger UI stays off (it would otherwise load from a CDN).')
        return False
    return True
