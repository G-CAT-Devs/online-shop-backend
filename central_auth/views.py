import secrets
from datetime import timedelta

from django.http import HttpResponseRedirect, JsonResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from rest_framework.exceptions import AuthenticationFailed as JWTAuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from . import oidc
from .identities import resolve_identity
from .models import AuthorizationAttempt, Completion

_ATTEMPT_AGE = timedelta(minutes=5)
_COMPLETION_AGE = timedelta(minutes=2)
_BROWSER_KEY = "central_auth_browser_binding"
_COMPLETION_KEY = "central_auth_completion"


def _secure(response):
    response["Cache-Control"] = "no-store, max-age=0"
    response["Pragma"] = "no-cache"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _error(status=400):
    return _secure(JsonResponse({"detail": "Central authentication failed."}, status=status))


def _browser(request, create=False):
    value = request.session.get(_BROWSER_KEY)
    if not isinstance(value, str) or not value:
        if not create:
            return None
        value = secrets.token_urlsafe(32)
        request.session[_BROWSER_KEY] = value
    return value


@require_GET
@ensure_csrf_cookie
def csrf(request):
    return _secure(JsonResponse({"csrfToken": get_token(request)}))


def _start(request, linking_user=None):
    try:
        config = oidc.get_config()
        metadata = oidc.discovery(config)
        browser = _browser(request, create=True)
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        now = timezone.now()
        # No global cleanup per request: expiry columns are indexed, and an operator should
        # schedule regular deletes of expired rows (see README).
        AuthorizationAttempt.objects.create(
            state_hash=oidc.digest(state), browser_hash=oidc.digest(browser), verifier=verifier,
            nonce=nonce, linking_user=linking_user, expires_at=now + _ATTEMPT_AGE,
        )
        return _secure(HttpResponseRedirect(oidc.authorization_url(config, metadata, state, nonce, verifier)))
    except oidc.AuthenticationFailed:
        return _error(503)


@require_GET
def start(request):
    return _start(request)


@require_POST
def link_start(request):
    # Explicit Bearer proof, plus Django CSRF protection. Do not rely on ambient sessions.
    try:
        authenticated = JWTAuthentication().authenticate(request)
    except (JWTAuthenticationFailed, InvalidToken, TokenError):
        return _error(401)
    if not authenticated or not authenticated[0].is_active:
        return _error(401)
    return _start(request, authenticated[0])


def _single(query, key, required=True):
    values = query.getlist(key)
    if len(values) != 1 or not values[0] or len(values[0]) > 4096:
        if not required and not values:
            return None
        raise oidc.AuthenticationFailed
    return values[0]


@require_GET
def callback(request):
    try:
        # Clear any prior unclaimed result, including after an unsuccessful new callback.
        request.session.pop(_COMPLETION_KEY, None)
        state = _single(request.GET, "state")
        if len(state) > 256:
            raise oidc.AuthenticationFailed
        browser = _browser(request)
        if not browser:
            raise oidc.AuthenticationFailed
        state_hash, browser_hash = oidc.digest(state), oidc.digest(browser)
        now = timezone.now()
        attempt = AuthorizationAttempt.objects.filter(state_hash=state_hash, browser_hash=browser_hash).first()
        if not attempt or attempt.expires_at <= now or attempt.consumed_at is not None:
            raise oidc.AuthenticationFailed
        # Conditional UPDATE is the single-use gate even with concurrent callbacks. Consume
        # before provider errors/network calls, so failures require a new authorization.
        consumed = AuthorizationAttempt.objects.filter(
            pk=attempt.pk, browser_hash=browser_hash, consumed_at__isnull=True, expires_at__gt=now
        ).update(consumed_at=now)
        if consumed != 1:
            raise oidc.AuthenticationFailed
        if request.GET.getlist("error"):
            raise oidc.AuthenticationFailed
        code = _single(request.GET, "code")
        config = oidc.get_config()
        metadata = oidc.discovery(config)
        claims = oidc.exchange_and_validate(config, metadata, code, attempt.verifier, attempt.nonce)
        user = resolve_identity(claims["iss"], claims["sub"], attempt.linking_user)
        ticket = secrets.token_urlsafe(32)
        Completion.objects.create(ticket_hash=oidc.digest(ticket), browser_hash=browser_hash,
                                  user=user, is_link=bool(attempt.linking_user_id),
                                  expires_at=timezone.now() + _COMPLETION_AGE)
        request.session[_COMPLETION_KEY] = ticket
        return _secure(HttpResponseRedirect(config.success_url))
    except oidc.AuthenticationFailed:
        return _error()


@require_POST
def complete(request):
    try:
        ticket = request.session.pop(_COMPLETION_KEY, None)
        browser = _browser(request)
        if not isinstance(ticket, str) or not ticket or not browser:
            raise oidc.AuthenticationFailed
        ticket_hash, browser_hash = oidc.digest(ticket), oidc.digest(browser)
        now = timezone.now()
        completion = Completion.objects.select_related("user").filter(
            ticket_hash=ticket_hash, browser_hash=browser_hash, expires_at__gt=now,
            consumed_at__isnull=True,
        ).first()
        if not completion or not completion.user.is_active:
            raise oidc.AuthenticationFailed
        consumed = Completion.objects.filter(pk=completion.pk, consumed_at__isnull=True,
                                             expires_at__gt=now).update(consumed_at=now)
        if consumed != 1:
            raise oidc.AuthenticationFailed
        if completion.is_link:
            return _secure(JsonResponse({"linked": True}))
        refresh = RefreshToken.for_user(completion.user)
        return _secure(JsonResponse({"access": str(refresh.access_token), "refresh": str(refresh)}))
    except oidc.AuthenticationFailed:
        return _error()
