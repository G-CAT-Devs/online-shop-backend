from django.conf import settings
from django.contrib.auth import get_user_model, logout
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from drf_yasg.utils import swagger_auto_schema
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView

from . import telegram as telegram_auth
from .serializers import (
    LogoutSerializer,
    MyTokenObtainPairSerializer,
    TelegramBotLoginSerializer,
    TelegramWidgetSerializer,
    UserRegisterSerializer,
)
from .throttling import (
    LoginIPThrottle,
    RegisterIPThrottle,
    TelegramBotIPThrottle,
    TelegramWidgetIPThrottle,
)

User = get_user_model()


class SwaggerSessionLogoutView(View):
    http_method_names = ["get", "post", "head", "options"]

    def get(self, request, *args, **kwargs):
        return self.logout(request)

    def post(self, request, *args, **kwargs):
        return self.logout(request)

    def logout(self, request):
        next_url = (
            request.GET.get("next") or request.POST.get("next") or reverse("schema-swagger-ui")
        )
        allowed_hosts = {request.get_host(), *settings.ALLOWED_HOSTS}

        if not url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts=allowed_hosts,
            require_https=request.is_secure(),
        ):
            next_url = reverse("schema-swagger-ui")

        logout(request)
        return redirect(next_url)


class UserRegisterView(generics.CreateAPIView):
    queryset = User.objects.all()
    authentication_classes = ()
    permission_classes = (AllowAny,)
    serializer_class = UserRegisterSerializer
    throttle_classes = (*generics.CreateAPIView.throttle_classes, RegisterIPThrottle)


class MyTokenObtainPairView(TokenObtainPairView):
    serializer_class = MyTokenObtainPairSerializer
    throttle_classes = (*TokenObtainPairView.throttle_classes, LoginIPThrottle)


def _telegram_tokens_response(user):
    refresh = RefreshToken.for_user(user)
    return Response(
        {"access": str(refresh.access_token), "refresh": str(refresh)},
        status=status.HTTP_200_OK,
    )


class _NoStoreTokenView(APIView):
    """Token responses must never land in shared caches or browser history."""

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response["Pragma"] = "no-cache"
        return response


class TelegramBotLoginView(_NoStoreTokenView):
    """POST /auth/telegram/bot-login/ — server-to-server bot login (issue #26).

    The bot asserts ``telegram_id`` from an authenticated Telegram update and
    proves itself with the shared key in ``X-Telegram-Bot-Key``. Returns
    SimpleJWT ``{access, refresh}`` for the resolved shop user (creating the
    account on first login, with an unusable password).
    """

    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = (*APIView.throttle_classes, TelegramBotIPThrottle)
    serializer_class = TelegramBotLoginSerializer

    @swagger_auto_schema(
        request_body=TelegramBotLoginSerializer,
        responses={200: "JWT access/refresh tokens.", 401: "Invalid bot key."},
        operation_summary="Telegram bot-login (server-to-server)",
    )
    def post(self, request):
        provided_key = request.headers.get("X-Telegram-Bot-Key")
        if not telegram_auth.check_bot_login_key(provided_key):
            return Response(
                {"detail": "Invalid bot key."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # Single authoritative check on the raw value (no duplicate serializer
        # coercion: bool/float/str/overflow must all be rejected as-is).
        telegram_id = request.data.get("telegram_id") if hasattr(request.data, "get") else None
        if not telegram_auth.is_valid_telegram_id(telegram_id):
            return Response(
                {"detail": "Invalid telegram_id."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = telegram_auth.resolve_telegram_user(telegram_id)
        except telegram_auth.TelegramAuthError as exc:
            return Response(
                {"detail": exc.detail},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        return _telegram_tokens_response(user)


class TelegramWidgetCallbackView(_NoStoreTokenView):
    """POST /auth/telegram/widget-callback/ — Login Widget verify (issue #26).

    Link-existing-only: the payload's HMAC (``hash``) and ``auth_date``
    freshness are verified with the bot token, then JWTs are minted *only*
    if the ``telegram_id`` is already provisioned (bot-login) and active.
    The widget never creates accounts and never links to a presented
    session — a signed-in (even staff) caller cannot claim an identity this
    way. Anyone else gets a generic 401 asking them to start the bot first.

    All payload problems (missing fields, unknown keys, non-scalar values,
    CR/LF, bad types, bad hash, expired) collapse to the same generic 401;
    verification runs on the raw payload before any serializer coercion.
    """

    # Signature alone decides: no auth classes, so a stale JWT or session
    # cookie can neither interfere with nor influence verification.
    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = (*APIView.throttle_classes, TelegramWidgetIPThrottle)
    serializer_class = TelegramWidgetSerializer

    @swagger_auto_schema(
        request_body=TelegramWidgetSerializer,
        responses={200: "JWT access/refresh tokens.", 401: "Invalid Telegram payload."},
        operation_summary="Telegram Login Widget callback (link-existing-only)",
    )
    def post(self, request):
        payload = request.data if isinstance(request.data, dict) else {}

        try:
            verified = telegram_auth.verify_widget_payload(payload)
        except telegram_auth.TelegramAuthError as exc:
            return Response(
                {"detail": exc.detail},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            user = telegram_auth.resolve_linked_telegram_user(verified["telegram_id"])
        except telegram_auth.TelegramAuthError as exc:
            return Response(
                {"detail": exc.detail},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        return _telegram_tokens_response(user)


class LogoutView(APIView):
    permission_classes = (IsAuthenticated,)

    @swagger_auto_schema(
        request_body=LogoutSerializer,
        responses={204: "Refresh token blacklisted successfully."},
    )
    def post(self, request):
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            token = RefreshToken(serializer.validated_data["refresh"])
            user_id = token.get(jwt_settings.USER_ID_CLAIM)
            request_user_id = getattr(request.user, jwt_settings.USER_ID_FIELD)
            if user_id is None or str(user_id) != str(request_user_id):
                raise TokenError("Token owner does not match request user")
            token.blacklist()
        except TokenError:
            return Response(
                {"detail": "Invalid refresh token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(status=status.HTTP_204_NO_CONTENT)
