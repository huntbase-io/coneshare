"""Sign in with Google (team console): end-to-end flow through the real views,
with Google's token endpoint and JWKS replaced by an in-process fake that
signs real RS256 ID tokens and enforces PKCE, client secret and one-time codes."""
import base64
import hashlib
import secrets
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from core import google_sso
from core.models import ExternalIdentity, LoginActivity

CLIENT_ID = "test-client.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret"
SITE = "https://console.example.test"

SSO_SETTINGS = dict(
    SITE_DOMAIN=SITE,
    GOOGLE_SSO_CLIENT_ID=CLIENT_ID,
    GOOGLE_SSO_CLIENT_SECRET=CLIENT_SECRET,
    GOOGLE_SSO_ALLOWED_DOMAINS=["huntbase.io"],
    GOOGLE_SSO_AUTO_CREATE_USERS=False,
    GOOGLE_SSO_DISABLE_PASSWORD_LOGIN=False,
    GOOGLE_SSO_ALLOW_TEST_PROVIDER=False,
    GOOGLE_SSO_ISSUER="",
    GOOGLE_SSO_AUTHORIZATION_ENDPOINT="",
    GOOGLE_SSO_TOKEN_ENDPOINT="",
    GOOGLE_SSO_JWKS_URI="",
)


class FakeGoogle:
    """Minimal stand-in for Google's token endpoint + JWKS."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "test-kid-1"
        self.pending: dict[str, dict] = {}
        self.used_codes: set[str] = set()
        self.claims: dict = {}
        self.token_overrides: dict = {}
        self.signing_key = self.key

    def jwks(self):
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        jwk.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        return {"keys": [jwk]}

    def authorize(self, auth_url: str, code: str | None = None) -> str:
        """Simulate the user approving at Google: remember the request, issue a code."""
        params = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items()}
        code = code or secrets.token_urlsafe(16)
        self.pending[code] = params
        return code

    def token_endpoint(self, url, data):
        assert url == google_sso.GOOGLE_TOKEN_ENDPOINT
        code = data["code"]
        if code in self.used_codes or code not in self.pending:
            raise google_sso.SSOError("token_exchange_failed", "invalid_grant")
        self.used_codes.add(code)
        req = self.pending.pop(code)
        assert data["client_id"] == CLIENT_ID
        assert data["client_secret"] == CLIENT_SECRET
        assert data["redirect_uri"] == req["redirect_uri"] == f"{SITE}/api/v1/auth/google/callback/"
        assert req["code_challenge_method"] == "S256"
        digest = hashlib.sha256(data["code_verifier"].encode()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != req["code_challenge"]:
            raise google_sso.SSOError("token_exchange_failed", "invalid_grant (pkce)")
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "azp": CLIENT_ID,
            "sub": "1000001",
            "email": "alice@huntbase.io",
            "email_verified": True,
            "hd": "huntbase.io",
            "name": "Alice Example",
            "nonce": req["nonce"],
            "iat": now,
            "exp": now + 3600,
        }
        claims.update(self.claims)
        claims = {k: v for k, v in claims.items() if v is not _DROP}
        token = jwt.encode(claims, self.signing_key, algorithm="RS256", headers={"kid": self.kid})
        return {"access_token": "ya29.fake", "id_token": token, "token_type": "Bearer"}


_DROP = object()


@pytest.fixture
def fake_google(monkeypatch):
    fake = FakeGoogle()
    monkeypatch.setattr(google_sso, "http_post_form", fake.token_endpoint)
    monkeypatch.setattr("google.oauth2.id_token._fetch_certs", lambda request, url: fake.jwks())
    return fake


@pytest.fixture(autouse=True)
def sso_settings():
    cache.clear()
    with override_settings(**SSO_SETTINGS):
        yield
    cache.clear()


@pytest.fixture
def alice(organization):
    from django.contrib.auth import get_user_model
    return get_user_model().objects.create_user(
        username="Alice@Huntbase.io", email="Alice@Huntbase.io", password="pw", organization=organization
    )


def _start(client, next_path=None):
    params = {"next": next_path} if next_path is not None else {}
    res = client.get("/api/v1/auth/google/start/", params)
    assert res.status_code == 302
    return res


def _sign_in(client, fake, next_path=None):
    """Run start -> (Google) -> callback; return the callback response."""
    start = _start(client, next_path)
    params = parse_qs(urlparse(start["Location"]).query)
    code = fake.authorize(start["Location"])
    return client.get("/api/v1/auth/google/callback/", {"state": params["state"][0], "code": code})


def _error_of(res):
    assert res.status_code == 302, res.status_code
    loc = urlparse(res["Location"])
    assert f"{loc.scheme}://{loc.netloc}" == SITE
    assert loc.path == "/login"
    return parse_qs(loc.query)["sso_error"][0]


@pytest.mark.django_db
class TestGoogleSSO:
    def test_start_redirects_to_google_with_pkce_state_nonce(self):
        client = APIClient()
        res = _start(client)
        loc = urlparse(res["Location"])
        assert f"{loc.scheme}://{loc.netloc}{loc.path}" == google_sso.GOOGLE_AUTHORIZATION_ENDPOINT
        q = {k: v[0] for k, v in parse_qs(loc.query).items()}
        assert q["client_id"] == CLIENT_ID
        assert q["redirect_uri"] == f"{SITE}/api/v1/auth/google/callback/"
        assert q["response_type"] == "code"
        assert q["scope"] == "openid email profile"
        assert q["hd"] == "huntbase.io"
        assert q["code_challenge_method"] == "S256"
        assert len(q["code_challenge"]) == 43
        assert len(q["state"]) >= 32 and len(q["nonce"]) >= 32
        cookie = res.cookies[google_sso.FLOW_COOKIE]
        assert cookie["httponly"] and cookie["samesite"] == "Lax"
        assert cookie["path"] == "/api/v1/auth/google/"
        assert cookie["secure"]  # SITE_DOMAIN is https
        # The flow id is not the state.
        assert cookie.value != q["state"]

    def test_redirect_uri_ignores_request_host(self):
        """Behind a proxy the redirect URI comes from SITE_DOMAIN, not forwarded headers."""
        client = APIClient()
        res = client.get(
            "/api/v1/auth/google/start/",
            HTTP_X_FORWARDED_HOST="evil.example",
            HTTP_X_FORWARDED_PROTO="http",
        )
        assert res.status_code == 302
        q = parse_qs(urlparse(res["Location"]).query)
        assert q["redirect_uri"][0] == f"{SITE}/api/v1/auth/google/callback/"

    def test_success_issues_normal_session_and_records_audit(self, fake_google, alice):
        client = APIClient(HTTP_USER_AGENT="pytest-browser")
        res = _sign_in(client, fake_google, next_path="/documents?folder=f1")
        assert res.status_code == 302
        assert res["Location"] == f"{SITE}/login/sso"
        assert "code=" not in res["Location"] and "token" not in res["Location"]
        handoff = res.cookies[google_sso.HANDOFF_COOKIE]
        assert handoff["httponly"] and handoff["samesite"] == "Strict"
        assert res.cookies[google_sso.FLOW_COOKIE].value == ""  # flow cookie cleared

        ex = client.post("/api/v1/auth/google/exchange/")
        assert ex.status_code == 200
        body = ex.json()
        assert body["next"] == "/documents?folder=f1"
        assert str(AccessToken(body["access"])["user_id"]) == str(alice.pk)

        # The tokens work exactly like password-login tokens (session-bound JWT).
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {body['access']}")
        me = api.get(f"/api/v1/users/{alice.pk}/")
        assert me.status_code == 200
        refreshed = APIClient().post("/api/v1/token/refresh/", {"refresh": body["refresh"]}, format="json")
        assert refreshed.status_code == 200

        activity = LoginActivity.objects.get(user=alice)
        assert activity.method == "google"
        assert activity.user_agent == "pytest-browser"
        identity = ExternalIdentity.objects.get(user=alice)
        assert identity.provider == "google" and identity.subject == "1000001"

    def test_handoff_is_single_use(self, fake_google, alice):
        client = APIClient()
        _sign_in(client, fake_google)
        cookie_value = client.cookies[google_sso.HANDOFF_COOKIE].value
        assert client.post("/api/v1/auth/google/exchange/").status_code == 200
        replay = APIClient()
        replay.cookies[google_sso.HANDOFF_COOKIE] = cookie_value
        res = replay.post("/api/v1/auth/google/exchange/")
        assert res.status_code == 400
        assert res.json()["code"] == "handoff_invalid"

    def test_exchange_without_cookie_fails(self):
        res = APIClient().post("/api/v1/auth/google/exchange/")
        assert res.status_code == 400

    def test_wrong_hosted_domain(self, fake_google, alice):
        fake_google.claims = {"hd": "evil.example"}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "domain_not_allowed"
        assert not LoginActivity.objects.exists()

    def test_missing_hd_with_allowed_email_suffix_is_refused(self, fake_google, alice):
        # Consumer Google account using an address at our domain: no hd claim.
        fake_google.claims = {"hd": _DROP}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "domain_not_allowed"

    def test_unverified_email(self, fake_google, alice):
        fake_google.claims = {"email_verified": False}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "email_unverified"

    def test_bad_state(self, fake_google, alice):
        client = APIClient()
        start = _start(client)
        flow_cookie = client.cookies[google_sso.FLOW_COOKIE].value
        code = fake_google.authorize(start["Location"])
        res = client.get("/api/v1/auth/google/callback/", {"state": "tampered", "code": code})
        assert _error_of(res) == "bad_state"
        # The flow is burnt: retrying with the right state and the old cookie also fails.
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        retry = APIClient()
        retry.cookies[google_sso.FLOW_COOKIE] = flow_cookie
        assert _error_of(retry.get("/api/v1/auth/google/callback/", {"state": state, "code": code})) == "bad_state"
        assert not LoginActivity.objects.exists()

    def test_callback_without_flow_cookie_is_refused(self, fake_google, alice):
        """Login CSRF: a callback URL replayed in another browser has no flow cookie."""
        client = APIClient()
        start = _start(client)
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        code = fake_google.authorize(start["Location"])
        victim = APIClient()
        assert _error_of(victim.get("/api/v1/auth/google/callback/", {"state": state, "code": code})) == "bad_state"

    def test_bad_nonce(self, fake_google, alice):
        fake_google.claims = {"nonce": "attacker-nonce"}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "bad_nonce"

    def test_replayed_callback(self, fake_google, alice):
        client = APIClient()
        start = _start(client)
        flow_cookie = client.cookies[google_sso.FLOW_COOKIE].value
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        code = fake_google.authorize(start["Location"])
        first = client.get("/api/v1/auth/google/callback/", {"state": state, "code": code})
        assert first["Location"] == f"{SITE}/login/sso"
        # Replay the exact same request, including the original flow cookie.
        replay = APIClient()
        replay.cookies[google_sso.FLOW_COOKIE] = flow_cookie
        assert _error_of(replay.get("/api/v1/auth/google/callback/", {"state": state, "code": code})) == "bad_state"
        assert LoginActivity.objects.filter(user=alice).count() == 1

    def test_replayed_code_in_new_flow_is_rejected_by_provider(self, fake_google, alice):
        client = APIClient()
        first_start = _start(client)
        code = fake_google.authorize(first_start["Location"])
        state = parse_qs(urlparse(first_start["Location"]).query)["state"][0]
        assert client.get("/api/v1/auth/google/callback/", {"state": state, "code": code}).status_code == 302
        # A fresh flow trying to reuse the old code: code is single-use and PKCE-bound.
        second = APIClient()
        s2 = _start(second)
        state2 = parse_qs(urlparse(s2["Location"]).query)["state"][0]
        assert _error_of(second.get("/api/v1/auth/google/callback/", {"state": state2, "code": code})) == "token_exchange_failed"

    def test_pkce_verifier_must_match(self, fake_google, alice, monkeypatch):
        real_exchange = google_sso.exchange_code
        monkeypatch.setattr(
            google_sso, "exchange_code", lambda config, code, verifier: real_exchange(config, code, "wrong" + verifier)
        )
        assert _error_of(_sign_in(APIClient(), fake_google)) == "token_exchange_failed"

    def test_invalid_signature(self, fake_google, alice):
        fake_google.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        assert _error_of(_sign_in(APIClient(), fake_google)) == "invalid_token"

    def test_wrong_audience(self, fake_google, alice):
        fake_google.claims = {"aud": "someone-else.apps.googleusercontent.com", "azp": _DROP}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "invalid_token"

    def test_wrong_issuer(self, fake_google, alice):
        fake_google.claims = {"iss": "https://evil.example"}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "invalid_token"

    def test_expired_token(self, fake_google, alice):
        fake_google.claims = {"exp": int(time.time()) - 60, "iat": int(time.time()) - 3700}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "invalid_token"

    def test_provider_error_param(self, fake_google, alice):
        client = APIClient()
        start = _start(client)
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        res = client.get("/api/v1/auth/google/callback/", {"state": state, "error": "access_denied"})
        assert _error_of(res) == "provider_error"

    def test_unknown_user_auto_create_off(self, fake_google):
        fake_google.claims = {"email": "nobody@huntbase.io"}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "user_not_found"
        from django.contrib.auth import get_user_model
        assert not get_user_model().objects.filter(email__iexact="nobody@huntbase.io").exists()

    def test_unknown_user_auto_create_on(self, fake_google, organization):
        from django.contrib.auth import get_user_model
        fake_google.claims = {"email": "New.Person@huntbase.io", "sub": "2000002", "name": "New Person"}
        with override_settings(GOOGLE_SSO_AUTO_CREATE_USERS=True):
            client = APIClient()
            res = _sign_in(client, fake_google)
            assert res["Location"] == f"{SITE}/login/sso"
            assert client.post("/api/v1/auth/google/exchange/").status_code == 200
        user = get_user_model().objects.get(email="new.person@huntbase.io")
        assert user.role == "member"
        assert not user.is_superuser and not user.is_staff
        assert user.organization_id == organization.id
        assert not user.has_usable_password()
        assert user.name == "New Person"

    def test_inactive_user(self, fake_google, alice):
        alice.is_active = False
        alice.save()
        assert _error_of(_sign_in(APIClient(), fake_google)) == "user_inactive"
        assert not LoginActivity.objects.exists()

    def test_user_deactivated_between_callback_and_exchange(self, fake_google, alice):
        client = APIClient()
        _sign_in(client, fake_google)
        alice.is_active = False
        alice.save()
        assert client.post("/api/v1/auth/google/exchange/").status_code == 400

    def test_email_match_is_case_insensitive(self, fake_google, alice):
        fake_google.claims = {"email": "alice@HUNTBASE.io"}
        client = APIClient()
        assert _sign_in(client, fake_google)["Location"] == f"{SITE}/login/sso"

    def test_identity_bound_to_first_google_subject(self, fake_google, alice):
        assert _sign_in(APIClient(), fake_google)["Location"] == f"{SITE}/login/sso"
        # Same mailbox, different Google account (e.g. deleted and recreated).
        fake_google.claims = {"sub": "9999999"}
        assert _error_of(_sign_in(APIClient(), fake_google)) == "identity_mismatch"

    @pytest.mark.parametrize("next_path", [
        "https://evil.example/phish",
        "//evil.example/phish",
        "/\\evil.example",
        "javascript:alert(1)",
        "/login?x=1",
        "/api/v1/token/",
        "documents",
    ])
    def test_open_redirect_attempts_fall_back_to_root(self, fake_google, alice, next_path):
        client = APIClient()
        res = _sign_in(client, fake_google, next_path=next_path)
        assert res["Location"] == f"{SITE}/login/sso"
        assert client.post("/api/v1/auth/google/exchange/").json()["next"] == "/"

    def test_disabled_feature_returns_404(self):
        with override_settings(GOOGLE_SSO_CLIENT_ID=""):
            client = APIClient()
            assert client.get("/api/v1/auth/google/start/").status_code == 404
            assert client.get("/api/v1/auth/google/callback/", {"state": "x", "code": "y"}).status_code == 404
            assert client.post("/api/v1/auth/google/exchange/").status_code == 404
            settings_res = client.get("/api/v1/public/settings/").json()
            assert settings_res["google_sso_enabled"] is False
            assert settings_res["password_login_disabled"] is False

    def test_enabled_requires_allowed_domains(self):
        with override_settings(GOOGLE_SSO_ALLOWED_DOMAINS=[]):
            assert APIClient().get("/api/v1/auth/google/start/").status_code == 404

    def test_overrides_without_opt_in_disable_feature(self):
        with override_settings(GOOGLE_SSO_TOKEN_ENDPOINT="http://mock.local/token"):
            assert google_sso.get_config() is None
            assert APIClient().get("/api/v1/auth/google/start/").status_code == 404

    def test_test_provider_overrides(self):
        with override_settings(
            GOOGLE_SSO_ALLOW_TEST_PROVIDER=True,
            GOOGLE_SSO_ISSUER="http://mock.local",
            GOOGLE_SSO_AUTHORIZATION_ENDPOINT="http://mock.local/authorize",
            GOOGLE_SSO_TOKEN_ENDPOINT="http://mock.local/token",
            GOOGLE_SSO_JWKS_URI="http://mock.local/jwks",
        ):
            config = google_sso.get_config()
            assert config.test_provider and config.issuers == ("http://mock.local",)
            res = _start(APIClient())
            assert res["Location"].startswith("http://mock.local/authorize?")
            assert APIClient().get("/api/v1/public/settings/").json()["google_sso_test_provider"] is True

    def test_public_settings_expose_flags(self):
        data = APIClient().get("/api/v1/public/settings/").json()
        assert data["google_sso_enabled"] is True
        assert data["google_sso_test_provider"] is False
        assert data["password_login_disabled"] is False


@pytest.mark.django_db
class TestPasswordLoginDisabled:
    def test_password_login_refused_for_everyone(self, user, admin_user):
        from django.contrib.auth import get_user_model
        superuser = get_user_model().objects.create_superuser(
            username="root@example.com", email="root@example.com", password="password"
        )
        with override_settings(GOOGLE_SSO_DISABLE_PASSWORD_LOGIN=True):
            for account in (user, admin_user, superuser):
                res = APIClient().post("/api/v1/token/", {"email": account.email, "password": "password"}, format="json")
                assert res.status_code == 403
                assert res.json()["code"] == "password_login_disabled"
            # Wrong password gets the same answer: no credential oracle.
            res = APIClient().post("/api/v1/token/", {"email": user.email, "password": "nope"}, format="json")
            assert res.status_code == 403
            assert not LoginActivity.objects.exists()
            data = APIClient().get("/api/v1/public/settings/").json()
            assert data["password_login_disabled"] is True
            assert data["enable_public_signup"] is False

    def test_signup_refused_when_password_login_disabled(self):
        with override_settings(GOOGLE_SSO_DISABLE_PASSWORD_LOGIN=True):
            res = APIClient().post(
                "/api/v1/signup/", {"email": "x@example.com", "password": "Str0ngPass!word"}, format="json"
            )
            assert res.status_code == 403

    def test_flag_ignored_when_sso_not_configured(self, user):
        """No lock-out: without working Google config, password login stays on."""
        with override_settings(GOOGLE_SSO_DISABLE_PASSWORD_LOGIN=True, GOOGLE_SSO_CLIENT_SECRET=""):
            res = APIClient().post("/api/v1/token/", {"email": user.email, "password": "password"}, format="json")
            assert res.status_code == 200

    def test_password_login_still_works_when_not_disabled(self, user):
        res = APIClient().post("/api/v1/token/", {"email": user.email, "password": "password"}, format="json")
        assert res.status_code == 200
        assert LoginActivity.objects.get(user=user).method == "password"


def test_safe_next_path_unit():
    assert google_sso.safe_next_path("/documents/abc?x=1#y") == "/documents/abc?x=1#y"
    for bad in [None, "", "http://x", "//x", "/\\x", "x", "/login", "/api/v1/x", "/a\nb", 5, "/" + "a" * 3000]:
        assert google_sso.safe_next_path(bad) == "/"


@pytest.mark.django_db
def test_unlink_command_allows_rebinding(fake_google, alice):
    from django.core.management import call_command
    assert _sign_in(APIClient(), fake_google)["Location"] == f"{SITE}/login/sso"
    fake_google.claims = {"sub": "9999999"}
    assert _error_of(_sign_in(APIClient(), fake_google)) == "identity_mismatch"
    call_command("google_sso_unlink", "alice@huntbase.io")
    assert _sign_in(APIClient(), fake_google)["Location"] == f"{SITE}/login/sso"
    assert ExternalIdentity.objects.get(user=alice).subject == "9999999"
