"""HTTP endpoints for Sign in with Google (see core/google_sso.py)."""
import logging
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.http import Http404, HttpResponseRedirect
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions, permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core import google_sso
from core.throttling import ClientIPScopedRateThrottle
from core.tokens import ConeshareRefreshToken

logger = logging.getLogger(__name__)
User = get_user_model()


def _login_redirect(error_code: str | None = None) -> HttpResponseRedirect:
    path = '/login'
    if error_code:
        path = f"/login?{urlencode({'sso_error': error_code})}"
    return HttpResponseRedirect(google_sso.site_url(path))


def _clear_cookie(response, name: str) -> None:
    response.delete_cookie(name, path=google_sso.COOKIE_PATH, samesite='Lax')


class _GoogleSSOBaseView(APIView):
    # Anonymous endpoints: never let a stale/invalid bearer token break sign-in.
    authentication_classes: list = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = 'google_sso'

    def initial(self, request, *args, **kwargs):
        self.sso_config = google_sso.get_config()
        if self.sso_config is None:
            raise Http404()
        super().initial(request, *args, **kwargs)


class _RedirectingSSOView(_GoogleSSOBaseView):
    """Browser-navigation endpoints: surface errors on the login page, not as JSON."""

    def handle_exception(self, exc):
        if isinstance(exc, exceptions.Throttled):
            response = _login_redirect('rate_limited')
            _clear_cookie(response, google_sso.FLOW_COOKIE)
            return response
        return super().handle_exception(exc)


@extend_schema(tags=['auth'], exclude=True)
class GoogleSSOStartView(_RedirectingSSOView):
    """Begin Google sign-in: set the flow cookie and redirect to Google."""

    def get(self, request):
        config = self.sso_config
        next_path = google_sso.safe_next_path(request.query_params.get('next'))
        flow_id, authorization_url = google_sso.begin_flow(config, next_path)
        if config.test_provider:
            logger.warning("Google sign-in started against TEST identity provider %s", config.authorization_endpoint)
        response = HttpResponseRedirect(authorization_url)
        response.set_cookie(
            google_sso.FLOW_COOKIE,
            flow_id,
            max_age=google_sso.FLOW_TTL_SECONDS,
            path=google_sso.COOKIE_PATH,
            secure=google_sso.cookie_secure(),
            httponly=True,
            # Lax is required: the callback arrives as a top-level navigation from Google.
            samesite='Lax',
        )
        response['Cache-Control'] = 'no-store'
        response['Referrer-Policy'] = 'no-referrer'
        return response


@extend_schema(tags=['auth'], exclude=True)
class GoogleSSOCallbackView(_RedirectingSSOView):
    """Google redirects here with ?code&state; finish sign-in server-side."""

    def get(self, request):
        config = self.sso_config
        flow_id = request.COOKIES.get(google_sso.FLOW_COOKIE)
        try:
            flow = google_sso.consume_flow(flow_id, request.query_params.get('state'))
            if request.query_params.get('error'):
                raise google_sso.SSOError('provider_error', f"provider returned {request.query_params.get('error')}")
            code = request.query_params.get('code')
            if not code:
                raise google_sso.SSOError('provider_error', 'missing code')
            raw_id_token = google_sso.exchange_code(config, code, flow['code_verifier'])
            claims = google_sso.verify_id_token(config, raw_id_token, flow['nonce'])
            user = google_sso.resolve_user(config, claims)
        except google_sso.SSOError as exc:
            logger.warning("Google sign-in refused (%s): %s", exc.code, exc.detail)
            response = _login_redirect(exc.code)
            _clear_cookie(response, google_sso.FLOW_COOKIE)
            response['Cache-Control'] = 'no-store'
            return response
        except Exception:
            logger.exception("Google sign-in failed unexpectedly")
            response = _login_redirect('server_error')
            _clear_cookie(response, google_sso.FLOW_COOKIE)
            return response

        user_logged_in.send(sender=user.__class__, request=request, user=user, login_method=google_sso.LOGIN_METHOD)
        handoff_id = google_sso.create_handoff(user, flow.get('next') or '/')
        response = HttpResponseRedirect(google_sso.site_url('/login/sso'))
        _clear_cookie(response, google_sso.FLOW_COOKIE)
        response.set_cookie(
            google_sso.HANDOFF_COOKIE,
            handoff_id,
            max_age=google_sso.HANDOFF_TTL_SECONDS,
            path=google_sso.COOKIE_PATH,
            secure=google_sso.cookie_secure(),
            httponly=True,
            samesite='Strict',
        )
        response['Cache-Control'] = 'no-store'
        response['Referrer-Policy'] = 'no-referrer'
        return response


class GoogleSSOExchangeResponseSerializer(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()
    next = serializers.CharField()


@extend_schema(tags=['auth'])
class GoogleSSOExchangeView(_GoogleSSOBaseView):
    """
    Exchange the one-time hand-off cookie set by the callback for the normal
    JWT pair. Single use, valid for 60 seconds, same-site requests only.
    """

    @extend_schema(request=None, responses={200: GoogleSSOExchangeResponseSerializer, 400: dict})
    def post(self, request):
        record = google_sso.consume_handoff(request.COOKIES.get(google_sso.HANDOFF_COOKIE))
        user = None
        if record:
            user = User.objects.filter(pk=record.get('user_id')).first()
        if user is None or not user.is_active:
            response = Response(
                {'detail': 'Sign-in session expired. Please try again.', 'code': 'handoff_invalid'},
                status=status.HTTP_400_BAD_REQUEST,
            )
            _clear_cookie(response, google_sso.HANDOFF_COOKIE)
            return response

        refresh = ConeshareRefreshToken.for_user(user)
        response = Response(
            {
                'access': str(refresh.access_token),
                'refresh': str(refresh),
                'next': google_sso.safe_next_path(record.get('next')),
            },
            status=status.HTTP_200_OK,
        )
        _clear_cookie(response, google_sso.HANDOFF_COOKIE)
        response['Cache-Control'] = 'no-store'
        return response
