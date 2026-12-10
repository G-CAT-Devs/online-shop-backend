import hashlib
import hmac
import json
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import UserProfile

User = get_user_model()

BOT_TOKEN = "123456789:TEST-telegram-bot-token-for-widget-tests-only"
BOT_LOGIN_KEY = "test-bot-login-key-0123456789abcdef"

TELEGRAM_SETTINGS = {
    "SHOP_TELEGRAM_BOT_TOKEN": BOT_TOKEN,
    "SHOP_TELEGRAM_BOT_LOGIN_KEY": BOT_LOGIN_KEY,
    "SHOP_TELEGRAM_WIDGET_MAX_AGE_SECONDS": 300,
    "SHOP_TELEGRAM_WIDGET_CLOCK_SKEW_SECONDS": 60,
}


def sign_widget(payload, bot_token=BOT_TOKEN):
    data_check_string = "\n".join(
        f"{key}={payload[key]}" for key in sorted(payload) if key != "hash"
    )
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    return hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()


def widget_payload(telegram_id=555000111, auth_date=None, bot_token=BOT_TOKEN, **extra):
    payload = {
        "id": telegram_id,
        "first_name": "Ali",
        "last_name": "Ahmadi",
        "username": "ali_tg",
        "photo_url": "https://example.com/photo.jpg",
        "auth_date": int(time.time()) if auth_date is None else auth_date,
    }
    payload.update(extra)
    payload["hash"] = sign_widget(payload, bot_token=bot_token)
    return payload


def provision_via_bot(client, telegram_id):
    response = client.post(
        reverse("auth_telegram_bot_login"),
        {"telegram_id": telegram_id},
        format="json",
        HTTP_X_TELEGRAM_BOT_KEY=BOT_LOGIN_KEY,
    )
    assert response.status_code == status.HTTP_200_OK, response.content
    return response


def token_user_id(token):
    # SimpleJWT versions differ on claim typing (str vs int); normalize.
    return int(AccessToken(token)[jwt_settings.USER_ID_CLAIM])


def make_user(username, telegram_id=None, is_active=True, is_staff=False):
    user = User.objects.create_user(
        username=username,
        password="password1234",
        is_active=is_active,
        is_staff=is_staff,
    )
    if telegram_id is not None:
        UserProfile.objects.create(user=user, telegram_id=telegram_id)
    return user


@override_settings(**TELEGRAM_SETTINGS)
class TelegramBotLoginTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("auth_telegram_bot_login")
        self.headers = {"HTTP_X_TELEGRAM_BOT_KEY": BOT_LOGIN_KEY}

    def bot_login(self, telegram_id=123456789, **headers):
        merged = {**self.headers, **headers}
        return self.client.post(self.url, {"telegram_id": telegram_id}, format="json", **merged)

    def test_first_bot_login_registers_user_with_unusable_password_and_jwt(self):
        response = self.bot_login()

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()["data"]
        self.assertIn("access", data)
        self.assertIn("refresh", data)

        profile = UserProfile.objects.get(telegram_id=123456789)
        user = profile.user
        self.assertEqual(token_user_id(data["access"]), user.pk)
        self.assertFalse(user.has_usable_password())
        self.assertNotIn(BOT_LOGIN_KEY, response.content.decode())

    def test_returning_bot_login_reuses_same_account(self):
        first = self.bot_login()
        second = self.bot_login()

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(
            token_user_id(first.json()["data"]["access"]),
            token_user_id(second.json()["data"]["access"]),
        )
        self.assertEqual(UserProfile.objects.filter(telegram_id=123456789).count(), 1)

    def test_bot_login_rejects_missing_and_wrong_key(self):
        missing = self.client.post(self.url, {"telegram_id": 1}, format="json")
        self.assertEqual(missing.status_code, status.HTTP_401_UNAUTHORIZED)

        wrong = self.bot_login(HTTP_X_TELEGRAM_BOT_KEY="wrong-key")
        self.assertEqual(wrong.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(UserProfile.objects.exists())

    def test_bot_login_requires_telegram_id(self):
        response = self.client.post(self.url, {}, format="json", **self.headers)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json()["errors"].get("detail"), "Invalid telegram_id."
        )

    def test_bot_login_rejects_non_integer_and_overflow_ids(self):
        for bad_id in (True, 1.5, "123456789", 0, -5, 2**63):
            with self.subTest(bad_id=repr(bad_id)):
                response = self.client.post(
                    self.url, {"telegram_id": bad_id}, format="json", **self.headers
                )
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(UserProfile.objects.exists())

    def test_bot_login_rejects_inactive_user(self):
        user = User.objects.create_user(username="inactive_tg", password=None)
        user.set_unusable_password()
        user.is_active = False
        user.save()
        UserProfile.objects.create(user=user, telegram_id=987654321)

        response = self.bot_login(telegram_id=987654321)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(SHOP_TELEGRAM_BOT_LOGIN_KEY=None)
    def test_bot_login_fails_closed_when_key_not_configured(self):
        response = self.bot_login()
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(UserProfile.objects.exists())


@override_settings(**TELEGRAM_SETTINGS)
class TelegramWidgetCallbackTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("auth_telegram_widget_callback")

    def test_valid_widget_payload_for_provisioned_identity_returns_jwt(self):
        bot_response = provision_via_bot(self.client, 555000111)
        bot_user_id = token_user_id(bot_response.json()["data"]["access"])

        response = self.client.post(self.url, widget_payload(), format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()["data"]
        self.assertEqual(token_user_id(data["access"]), bot_user_id)
        self.assertEqual(UserProfile.objects.filter(telegram_id=555000111).count(), 1)

    def test_widget_never_provisions_unprovisioned_identity(self):
        response = self.client.post(self.url, widget_payload(), format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(UserProfile.objects.exists())

    def test_widget_does_not_link_to_authenticated_session(self):
        web_user = make_user("webuser")
        self.client.force_authenticate(user=web_user)

        response = self.client.post(self.url, widget_payload(telegram_id=777), format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(UserProfile.objects.filter(user=web_user).exists())

    def test_widget_does_not_link_or_steal_for_staff_session(self):
        owner = make_user("owner", telegram_id=888)
        staff = make_user("boss", is_staff=True)
        self.client.force_authenticate(user=staff)

        response = self.client.post(self.url, widget_payload(telegram_id=888), format="json")

        # A staff session gets no special treatment: the valid widget for an
        # already-provisioned identity resolves to its owner, never to staff.
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(token_user_id(response.json()["data"]["access"]), owner.pk)
        self.assertFalse(UserProfile.objects.filter(user=staff).exists())

    def test_tampered_payload_is_rejected(self):
        provision_via_bot(self.client, 555000111)
        payload = widget_payload()
        payload["username"] = "someone_else"  # tamper after signing

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_payload_signed_with_wrong_token_is_rejected(self):
        provision_via_bot(self.client, 555000111)
        payload = widget_payload(bot_token="999:wrong-bot-token")

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_expired_and_future_payloads_are_rejected(self):
        provision_via_bot(self.client, 555000111)
        # Older than the 300s replay window.
        expired = widget_payload(auth_date=int(time.time()) - 301)
        response = self.client.post(self.url, expired, format="json")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

        provision_via_bot(self.client, 555000222)
        # Beyond the 60s clock-skew tolerance.
        future = widget_payload(telegram_id=555000222, auth_date=int(time.time()) + 120)
        response = self.client.post(self.url, future, format="json")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_payload_within_clock_skew_is_accepted(self):
        provision_via_bot(self.client, 555000333)
        within_skew = widget_payload(telegram_id=555000333, auth_date=int(time.time()) + 30)
        response = self.client.post(self.url, within_skew, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_missing_hash_is_rejected_with_generic_401(self):
        payload = widget_payload()
        payload.pop("hash")

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_unknown_keys_are_rejected_before_hmac(self):
        provision_via_bot(self.client, 555000111)
        payload = widget_payload()
        payload["is_staff"] = True  # even correctly re-signed extras are rejected
        payload["hash"] = sign_widget(payload)

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_crlf_injection_is_rejected_before_hmac(self):
        provision_via_bot(self.client, 555000111)
        # Canonical string would be "…\nfirst_name=Evil\nid=555…" — ambiguous.
        payload = widget_payload(first_name="Evil\nid=999")
        payload["hash"] = sign_widget(payload)

        response = self.client.post(self.url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_non_scalar_and_bad_typed_values_are_rejected(self):
        provision_via_bot(self.client, 555000111)
        base = widget_payload()

        cases = []
        nested = dict(base, username=["ali_tg"])
        nested["hash"] = sign_widget(nested)
        cases.append(nested)

        as_str = dict(base, id="555000111")
        as_str["hash"] = sign_widget(as_str)
        cases.append(as_str)

        as_float = dict(base, auth_date=float(base["auth_date"]))
        as_float["hash"] = sign_widget(as_float)
        cases.append(as_float)

        as_bool = dict(base, id=True)
        as_bool["hash"] = sign_widget(as_bool)
        cases.append(as_bool)

        for payload in cases:
            with self.subTest(payload=payload.get("username", payload.get("id"))):
                response = self.client.post(self.url, payload, format="json")
                self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_non_hex_and_non_ascii_hashes_are_rejected(self):
        provision_via_bot(self.client, 555000111)
        for bad_hash in ("not-hex-at-all", "é" * 64, "ab" * 32 + "zz", "ab" * 16):
            with self.subTest(bad_hash=bad_hash[:8]):
                payload = widget_payload()
                payload["hash"] = bad_hash
                response = self.client.post(self.url, payload, format="json")
                self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_widget_rejects_inactive_linked_user(self):
        make_user("inactive_widget", telegram_id=4242, is_active=False)

        response = self.client.post(self.url, widget_payload(telegram_id=4242), format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(SHOP_TELEGRAM_BOT_TOKEN=None)
    def test_widget_fails_closed_when_bot_token_not_configured(self):
        response = self.client.post(self.url, widget_payload(), format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


@override_settings(
    **TELEGRAM_SETTINGS,
    REST_FRAMEWORK={
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {
            **settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"],
            "auth_telegram_bot": "2/minute",
            "auth_telegram_widget": "2/minute",
        },
    },
)
class TelegramThrottleTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_bot_login_is_rate_limited_in_its_own_scope(self):
        url = reverse("auth_telegram_bot_login")
        for _ in range(2):
            response = self.client.post(
                url,
                {"telegram_id": 42},
                format="json",
                HTTP_X_TELEGRAM_BOT_KEY=BOT_LOGIN_KEY,
                REMOTE_ADDR="203.0.113.9",
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)
        blocked = self.client.post(
            url,
            {"telegram_id": 42},
            format="json",
            HTTP_X_TELEGRAM_BOT_KEY=BOT_LOGIN_KEY,
            REMOTE_ADDR="203.0.113.9",
        )
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", blocked)

    def test_widget_scope_is_independent_of_bot_scope(self):
        # Exhaust the bot IP bucket, then prove the widget bucket still works.
        bot_url = reverse("auth_telegram_bot_login")
        for _ in range(2):
            self.client.post(
                bot_url,
                {"telegram_id": 43},
                format="json",
                HTTP_X_TELEGRAM_BOT_KEY=BOT_LOGIN_KEY,
                REMOTE_ADDR="203.0.113.9",
            )
        provisioned = self.client.post(
            bot_url,
            {"telegram_id": 555000444},
            format="json",
            HTTP_X_TELEGRAM_BOT_KEY=BOT_LOGIN_KEY,
            REMOTE_ADDR="203.0.113.10",
        )
        self.assertEqual(provisioned.status_code, status.HTTP_200_OK)

        response = self.client.post(
            reverse("auth_telegram_widget_callback"),
            widget_payload(telegram_id=555000444),
            format="json",
            REMOTE_ADDR="203.0.113.9",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)


@override_settings(**TELEGRAM_SETTINGS)
class TelegramResponseHardeningTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_token_responses_are_no_store(self):
        bot_response = self.client.post(
            reverse("auth_telegram_bot_login"),
            {"telegram_id": 606060},
            format="json",
            HTTP_X_TELEGRAM_BOT_KEY=BOT_LOGIN_KEY,
        )
        self.assertEqual(bot_response.status_code, status.HTTP_200_OK)
        self.assertIn("no-store", bot_response.headers.get("Cache-Control", ""))

        widget_response = self.client.post(
            reverse("auth_telegram_widget_callback"),
            widget_payload(telegram_id=606060),
            format="json",
        )
        self.assertEqual(widget_response.status_code, status.HTTP_200_OK)
        self.assertIn("no-store", widget_response.headers.get("Cache-Control", ""))

    def test_widget_errors_never_echo_hash_or_bot_token(self):
        payload = widget_payload()
        payload["hash"] = "deadbeef" * 8
        response = self.client.post(
            reverse("auth_telegram_widget_callback"), payload, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        body = response.content.decode()
        self.assertNotIn("deadbeef", body)
        self.assertNotIn(BOT_TOKEN, body)
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))

    def test_widget_ignores_stale_authorization_header(self):
        provision_via_bot(self.client, 707070)
        response = self.client.post(
            reverse("auth_telegram_widget_callback"),
            widget_payload(telegram_id=707070),
            format="json",
            HTTP_AUTHORIZATION="Bearer stale.invalid.token",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_widget_accepts_uppercase_hex_of_valid_signature(self):
        # Telegram sends lowercase; uppercase hex of the same signature is
        # equivalent hex and verifies after normalization.
        provision_via_bot(self.client, 808080)
        payload = widget_payload(telegram_id=808080)
        payload["hash"] = payload["hash"].upper()

        response = self.client.post(
            reverse("auth_telegram_widget_callback"), payload, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_widget_lone_surrogate_value_is_generic_401_not_500(self):
        provision_via_bot(self.client, 909090)
        # Sign a clean payload, then mutate the name to a lone surrogate and
        # send it as raw ASCII JSON (ensure_ascii escapes it as \ud800):
        # the verifier must reject it generically, never 500 on encode.
        payload = widget_payload(telegram_id=909090)
        payload["first_name"] = "\ud800x"
        raw_body = json.dumps(payload, ensure_ascii=True).encode("ascii")

        response = self.client.post(
            reverse("auth_telegram_widget_callback"),
            raw_body,
            content_type="application/json",
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))
