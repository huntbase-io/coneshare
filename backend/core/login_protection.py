"""
Per-account backoff for password sign-in (POST /api/v1/token/).

Failed attempts are counted per account (from Django's ``user_login_failed``
signal, which SimpleJWT's serializer triggers through ``authenticate()``).
After LOGIN_LOCKOUT_THRESHOLD failures the account is locked for
LOGIN_LOCKOUT_BASE_SECONDS, doubling with each further failure up to
LOGIN_LOCKOUT_MAX_SECONDS. A successful sign-in clears the counters. The lock
is enforced by core.throttling.LoginRateThrottle (HTTP 429 with Retry-After).

Break-glass: ``python manage.py clear_login_lockout <email>`` (or ``--all``),
or wait for the lock to expire. Locks only block the token endpoint; they never
change the password or the account.
"""
import hashlib
import logging
import time

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.cache import cache
from django.dispatch import receiver


logger = logging.getLogger(__name__)

FAIL_KEY = 'login_fail:%s'
LOCK_KEY = 'login_lock:%s'


def _account_hash(email):
    normalized = (email or '').strip().lower()
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:32]


def _enabled():
    return getattr(settings, 'LOGIN_LOCKOUT_ENABLED', True)


def lockout_remaining(email):
    """Seconds left on the account's lock, or 0."""
    if not _enabled():
        return 0
    account = _account_hash(email)
    if not account:
        return 0
    until = cache.get(LOCK_KEY % account)
    if not until:
        return 0
    remaining = int(until - time.time())
    return remaining if remaining > 0 else 0


def record_failure(email):
    if not _enabled():
        return
    account = _account_hash(email)
    if not account:
        return
    window = getattr(settings, 'LOGIN_LOCKOUT_WINDOW_SECONDS', 3600)
    threshold = getattr(settings, 'LOGIN_LOCKOUT_THRESHOLD', 5)
    base = getattr(settings, 'LOGIN_LOCKOUT_BASE_SECONDS', 30)
    ceiling = getattr(settings, 'LOGIN_LOCKOUT_MAX_SECONDS', 900)

    key = FAIL_KEY % account
    if cache.add(key, 1, timeout=window):
        failures = 1
    else:
        try:
            failures = cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout=window)
            failures = 1

    if failures >= threshold:
        lock_seconds = min(ceiling, base * (2 ** (failures - threshold)))
        cache.set(LOCK_KEY % account, time.time() + lock_seconds, timeout=lock_seconds)
        logger.warning(
            'Console sign-in locked for %ss after %s failed attempts (account %s)',
            lock_seconds, failures, account[:8],
        )


def clear(email=None):
    """Clear counters for one account, or every account when email is None."""
    if email is None:
        if hasattr(cache, 'delete_pattern'):
            cache.delete_pattern('*login_fail:*')
            cache.delete_pattern('*login_lock:*')
        return
    account = _account_hash(email)
    if account:
        cache.delete_many([FAIL_KEY % account, LOCK_KEY % account])


@receiver(user_login_failed, dispatch_uid='coneshare_login_protection_failed')
def _on_login_failed(sender, credentials=None, request=None, **kwargs):
    credentials = credentials or {}
    record_failure(credentials.get('email') or credentials.get('username') or '')


@receiver(user_logged_in, dispatch_uid='coneshare_login_protection_logged_in')
def _on_logged_in(sender, request=None, user=None, **kwargs):
    if user is not None:
        clear(getattr(user, 'email', None) or '')
