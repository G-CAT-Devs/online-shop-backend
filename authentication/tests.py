from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()


class AuthenticationTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.register_url = reverse("auth_register")
        self.login_url = reverse("auth_login")
        self.refresh_url = reverse("auth_refresh")
        self.logout_url = reverse("auth_logout")

        self.user_data = {
            "username": "authuser",
            "email": "authuser@example.com",
            "password": "strongpassword123",
            "password_confirm": "strongpassword123",
            "first_name": "Auth",
            "last_name": "User",
        }

    def test_user_registration_success(self):
        response = self.client.post(self.register_url, self.user_data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        # Verify user was created in DB
        self.assertTrue(User.objects.filter(username=self.user_data["username"]).exists())

        # Verify response formatting
        json_data = response.json()
        self.assertTrue(json_data["status"])
        self.assertEqual(json_data["message"], "The operation was successful")
        self.assertEqual(json_data["data"]["username"], self.user_data["username"])
        self.assertNotIn("password", json_data["data"])
        self.assertNotIn("password_confirm", json_data["data"])
        self.assertNotIn(self.user_data["password"], response.content.decode())
        user = User.objects.get(username=self.user_data["username"])
        self.assertNotEqual(user.password, self.user_data["password"])
        self.assertTrue(user.check_password(self.user_data["password"]))

    def test_user_registration_password_mismatch(self):
        bad_data = self.user_data.copy()
        bad_data["password_confirm"] = "differentpassword"

        response = self.client.post(self.register_url, bad_data)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        json_data = response.json()
        self.assertFalse(json_data["status"])
        self.assertIn("password", json_data["errors"])

    def test_registration_rejects_weak_and_user_similar_passwords(self):
        for password in ("123", self.user_data["username"]):
            with self.subTest(password=password):
                payload = {**self.user_data, "password": password, "password_confirm": password}
                response = self.client.post(self.register_url, payload)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("password", response.json()["errors"])
                self.assertFalse(User.objects.filter(username=self.user_data["username"]).exists())

    def test_user_login_success(self):
        # First, create the user
        User.objects.create_user(
            username=self.user_data["username"],
            email=self.user_data["email"],
            password=self.user_data["password"],
        )

        # Post to login
        response = self.client.post(
            self.login_url,
            {"username": self.user_data["username"], "password": self.user_data["password"]},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        json_data = response.json()
        self.assertTrue(json_data["status"])
        self.assertIn("access", json_data["data"])
        self.assertIn("refresh", json_data["data"])
        self.assertEqual(json_data["data"]["user"]["username"], self.user_data["username"])
        self.assertNotIn("password", json_data["data"]["user"])
        self.assertNotIn(self.user_data["password"], response.content.decode())

    def test_user_login_invalid_credentials(self):
        response = self.client.post(
            self.login_url, {"username": "nonexistent", "password": "wrongpassword"}
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

        json_data = response.json()
        self.assertFalse(json_data["status"])

    def test_token_refresh(self):
        # Create user & login to get refresh token
        User.objects.create_user(
            username=self.user_data["username"],
            email=self.user_data["email"],
            password=self.user_data["password"],
        )
        login_response = self.client.post(
            self.login_url,
            {"username": self.user_data["username"], "password": self.user_data["password"]},
        )
        refresh_token = login_response.json()["data"]["refresh"]

        # Post to refresh
        response = self.client.post(self.refresh_url, {"refresh": refresh_token})
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        json_data = response.json()
        self.assertTrue(json_data["status"])
        self.assertIn("access", json_data["data"])

    def test_user_logout_blacklists_token(self):
        # Create user & login
        User.objects.create_user(
            username=self.user_data["username"],
            email=self.user_data["email"],
            password=self.user_data["password"],
        )
        login_response = self.client.post(
            self.login_url,
            {"username": self.user_data["username"], "password": self.user_data["password"]},
        )
        access_token = login_response.json()["data"]["access"]
        refresh_token = login_response.json()["data"]["refresh"]

        # Authenticate with JWT token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")

        # Logout
        response = self.client.post(self.logout_url, {"refresh": refresh_token})
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

        # Verify refresh token is blacklisted in database
        self.assertTrue(BlacklistedToken.objects.exists())

    def test_user_logout_requires_refresh_token(self):
        user = User.objects.create_user(
            username=self.user_data["username"],
            email=self.user_data["email"],
            password=self.user_data["password"],
        )
        self.client.force_authenticate(user=user)

        response = self.client.post(self.logout_url, {})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("refresh", response.json()["errors"])

    def test_logout_cannot_blacklist_another_users_refresh(self):
        attacker = User.objects.create_user(username="attacker", password="password1234")
        victim = User.objects.create_user(username="victim", password="password1234")
        attacker_refresh = RefreshToken.for_user(attacker)
        victim_refresh = RefreshToken.for_user(victim)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {attacker_refresh.access_token}")

        response = self.client.post(self.logout_url, {"refresh": str(victim_refresh)})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(BlacklistedToken.objects.filter(token__jti=victim_refresh["jti"]).exists())
        refresh_response = self.client.post(self.refresh_url, {"refresh": str(victim_refresh)})
        self.assertEqual(refresh_response.status_code, status.HTTP_200_OK)

    def test_logout_rejects_bad_expired_wrong_type_and_blacklisted_tokens(self):
        user = User.objects.create_user(username="owner", password="password1234")
        refresh = RefreshToken.for_user(user)
        expired = RefreshToken.for_user(user)
        expired.set_exp(lifetime=timedelta(seconds=-1))
        revoked = RefreshToken.for_user(user)
        revoked.blacklist()
        self.client.force_authenticate(user=user)

        for token in ("invalid.token", str(expired), str(refresh.access_token), str(revoked)):
            with self.subTest(token_type=token[:12]):
                response = self.client.post(self.logout_url, {"refresh": token})
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(response.json()["errors"]["detail"], "Invalid refresh token.")
                self.assertNotIn(token, response.content.decode())

    def test_logout_rejects_refresh_with_missing_owner_claim(self):
        user = User.objects.create_user(username="owner", password="password1234")
        refresh = RefreshToken.for_user(user)
        del refresh[jwt_settings.USER_ID_CLAIM]
        self.client.force_authenticate(user=user)

        response = self.client.post(self.logout_url, {"refresh": str(refresh)})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(BlacklistedToken.objects.filter(token__jti=refresh["jti"]).exists())

    def test_logout_sanitizes_token_error_details(self):
        user = User.objects.create_user(username="owner", password="password1234")
        self.client.force_authenticate(user=user)
        with patch("authentication.views.RefreshToken", side_effect=TokenError("secret traceback")):
            response = self.client.post(self.logout_url, {"refresh": "fake-secret-token"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.json()["errors"]["detail"], "Invalid refresh token.")
        self.assertNotIn("secret", response.content.decode())

    def test_unauthenticated_logout_cannot_blacklist_refresh(self):
        user = User.objects.create_user(username="owner", password="password1234")
        refresh = RefreshToken.for_user(user)
        response = self.client.post(self.logout_url, {"refresh": str(refresh)})
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(BlacklistedToken.objects.filter(token__jti=refresh["jti"]).exists())


@override_settings(
    REST_FRAMEWORK={
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {
            "auth_login": "2/minute",
            "auth_register": "2/hour",
        },
        "NUM_PROXIES": None,
    }
)
class AuthenticationThrottleTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_unauthenticated_login_attempts_are_rate_limited(self):
        url = reverse("auth_login")
        payload = {"username": "missing", "password": "wrong"}
        for _ in range(2):
            response = self.client.post(url, payload, REMOTE_ADDR="203.0.113.1")
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        response = self.client.post(url, payload, REMOTE_ADDR="203.0.113.1")
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", response)

    def test_login_throttle_is_per_ip_even_for_authenticated_callers(self):
        url = reverse("auth_login")
        payload = {"username": "missing", "password": "wrong"}
        user = User.objects.create_user(username="caller", password="password1234")
        self.client.force_authenticate(user=user)
        for forwarded_for in ("1.1.1.1", "2.2.2.2"):
            response = self.client.post(
                url, payload, REMOTE_ADDR="203.0.113.1", HTTP_X_FORWARDED_FOR=forwarded_for
            )
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        blocked = self.client.post(
            url, payload, REMOTE_ADDR="203.0.113.1", HTTP_X_FORWARDED_FOR="3.3.3.3"
        )
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", blocked)
        other_ip = self.client.post(url, payload, REMOTE_ADDR="203.0.113.2")
        self.assertEqual(other_ip.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_spoofed_authorization_headers_cannot_bypass_login_throttle(self):
        url = reverse("auth_login")
        payload = {"username": "missing", "password": "wrong"}
        for attempt in range(3):
            response = self.client.post(
                url,
                payload,
                REMOTE_ADDR="203.0.113.1",
                HTTP_AUTHORIZATION=f"Bearer invalid{attempt}",
            )
            expected = (
                status.HTTP_401_UNAUTHORIZED if attempt < 2 else status.HTTP_429_TOO_MANY_REQUESTS
            )
            self.assertEqual(response.status_code, expected)

    def test_spoofed_authorization_headers_cannot_bypass_register_throttle(self):
        url = reverse("auth_register")
        for attempt in range(3):
            response = self.client.post(
                url, {}, REMOTE_ADDR="203.0.113.1", HTTP_AUTHORIZATION=f"Bearer invalid{attempt}"
            )
            expected = (
                status.HTTP_400_BAD_REQUEST if attempt < 2 else status.HTTP_429_TOO_MANY_REQUESTS
            )
            self.assertEqual(response.status_code, expected)

    def test_register_throttle_is_independent_and_applies_to_authenticated_callers(self):
        user = User.objects.create_user(username="caller", password="password1234")
        self.client.force_authenticate(user=user)
        url = reverse("auth_register")
        for _ in range(2):
            response = self.client.post(url, {}, REMOTE_ADDR="203.0.113.1")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        response = self.client.post(url, {}, REMOTE_ADDR="203.0.113.1")
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        login_response = self.client.post(
            reverse("auth_login"),
            {"username": "missing", "password": "wrong"},
            REMOTE_ADDR="203.0.113.1",
        )
        self.assertEqual(login_response.status_code, status.HTTP_401_UNAUTHORIZED)
