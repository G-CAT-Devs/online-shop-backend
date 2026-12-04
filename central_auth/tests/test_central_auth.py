import base64
import hashlib
import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from central_auth import oidc
from central_auth.identities import resolve_identity
from central_auth.models import AuthorizationAttempt, CentralIdentity, Completion


SETTINGS = {
    "CENTRAL_AUTH_ISSUER": "https://auth.example.test",
    "CENTRAL_AUTH_CLIENT_ID": "shop",
    "CENTRAL_AUTH_CLIENT_SECRET": "s" * 32,
    "CENTRAL_AUTH_REDIRECT_URI": "https://shop.example.test/api/v1/auth/central/callback/",
    "CENTRAL_AUTH_SUCCESS_URL": "https://shop.example.test/auth/complete/",
    "CSRF_COOKIE_HTTPONLY": True,
}
BASE = "/api/v1/auth/central/"
METADATA = {
    "issuer": SETTINGS["CENTRAL_AUTH_ISSUER"],
    "authorization_endpoint": "https://auth.example.test/oauth/authorize",
    "token_endpoint": "https://auth.example.test/oauth/token",
    "jwks_uri": "https://auth.example.test/.well-known/jwks.json",
    "response_types_supported": ["code"],
    "code_challenge_methods_supported": ["S256"],
    "id_token_signing_alg_values_supported": ["RS256"],
    "token_endpoint_auth_methods_supported": ["client_secret_post"],
}
PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_JWK = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key()))
PUBLIC_JWK.update({"kid": "test-key", "alg": "RS256", "use": "sig"})


def id_token(nonce, key=PRIVATE_KEY, **changes):
    now = int(timezone.now().timestamp())
    claims = {"iss": SETTINGS["CENTRAL_AUTH_ISSUER"], "aud": "shop", "sub": "subject-1",
              "iat": now, "exp": now + 300, "nonce": nonce}
    claims.update(changes)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key"})


class MockResponse:
    def __init__(self, value, status=200):
        self.status_code = status
        self.data = json.dumps(value).encode()
        self.closed = False

    def iter_content(self, chunk_size):
        yield self.data

    def close(self):
        self.closed = True


@override_settings(**SETTINGS)
class OidcTests(TestCase):
    def test_missing_and_insecure_config_fail_closed(self):
        for name, value in [("CENTRAL_AUTH_CLIENT_SECRET", ""),
                            ("CENTRAL_AUTH_CLIENT_SECRET", "short"),
                            ("CENTRAL_AUTH_ISSUER", "http://auth.example.test"),
                            ("CENTRAL_AUTH_REDIRECT_URI", "https://evil.test/#fragment"),
                            ("CENTRAL_AUTH_REDIRECT_URI", "https://shop.example.test/unrelated/"),
                            ("CENTRAL_AUTH_SUCCESS_URL", "https://shop.test/?token=bad"),
                            ("SESSION_ENGINE", "django.contrib.sessions.backends.signed_cookies")]:
            with self.subTest(name=name, value=value), override_settings(**{name: value}):
                with self.assertRaises(oidc.AuthenticationFailed):
                    oidc.get_config()

    def test_discovery_requires_s256_and_expected_capabilities(self):
        for key in ("code_challenge_methods_supported", "response_types_supported",
                    "token_endpoint_auth_methods_supported", "id_token_signing_alg_values_supported"):
            bad = {**METADATA}
            bad.pop(key)
            with self.subTest(key=key), patch("central_auth.oidc._response_json", return_value=bad):
                with self.assertRaises(oidc.AuthenticationFailed):
                    oidc.discovery(oidc.get_config())
        for key, value in [("issuer", "https://wrong.test"),
                           ("jwks_uri", "https://evil.test/keys"),
                           ("token_endpoint", "https://auth.example.test/endpoint?secret=x")]:
            bad = {**METADATA, key: value}
            with self.subTest(key=key), patch("central_auth.oidc._response_json", return_value=bad):
                with self.assertRaises(oidc.AuthenticationFailed):
                    oidc.discovery(oidc.get_config())

    def test_real_panel_metadata_cannot_silently_downgrade(self):
        # Panel lib/oidc.ts currently advertises no PKCE and implementation ignores verifier.
        panel_metadata = {**METADATA}
        panel_metadata.pop("code_challenge_methods_supported")
        with patch("central_auth.oidc._response_json", return_value=panel_metadata):
            response = self.client.get(BASE + "start/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(AuthorizationAttempt.objects.count(), 0)

    def validate_token(self, token):
        replies = [{"id_token": token}, {"keys": [PUBLIC_JWK]}]
        with patch("central_auth.oidc._response_json", side_effect=replies) as request:
            result = oidc.exchange_and_validate(oidc.get_config(), METADATA, "code", "verifier", "expected-nonce")
        self.assertEqual(request.call_args_list[0].kwargs["data"]["code_verifier"], "verifier")
        return result

    def test_signed_valid_token(self):
        result = self.validate_token(id_token("expected-nonce"))
        self.assertEqual(result, {"iss": SETTINGS["CENTRAL_AUTH_ISSUER"], "sub": "subject-1"})

    def test_invalid_signature_claims_and_replay_nonce(self):
        now = int(timezone.now().timestamp())
        bad_tokens = [
            id_token("expected-nonce", key=OTHER_KEY),
            id_token("wrong-nonce"),
            id_token("expected-nonce", aud="wrong-client"),
            id_token("expected-nonce", iss="https://wrong.test"),
            id_token("expected-nonce", exp=now - 1),
            id_token("expected-nonce", iat=now + 600),
            id_token("expected-nonce", sub=""),
            id_token("expected-nonce", sub="a\x00b"),
            id_token("expected-nonce", sub="non-ascii-متن"),
            id_token("expected-nonce", aud=["shop", "other"], azp="other"),
            "not-a-token",
        ]
        for token in bad_tokens:
            with self.subTest(token=token[:20]), self.assertRaises(oidc.AuthenticationFailed):
                self.validate_token(token)

    def test_jwks_ambiguous_and_unknown_keys_rejected(self):
        token = id_token("expected-nonce")
        for keys in [[], [PUBLIC_JWK, PUBLIC_JWK], [{**PUBLIC_JWK, "kid": "other"}],
                     [{**PUBLIC_JWK, "alg": "HS256"}]]:
            with self.subTest(keys=keys), patch("central_auth.oidc._response_json", side_effect=[
                {"id_token": token}, {"keys": keys}
            ]), self.assertRaises(oidc.AuthenticationFailed):
                oidc.exchange_and_validate(oidc.get_config(), METADATA, "code", "verifier", "expected-nonce")

    def test_network_is_bounded_and_redirects_disabled(self):
        response = MockResponse(METADATA)
        with patch("central_auth.oidc.requests.request", return_value=response) as req:
            self.assertEqual(oidc.discovery(oidc.get_config()), METADATA)
        self.assertFalse(req.call_args.kwargs["allow_redirects"])
        self.assertTrue(req.call_args.kwargs["stream"])
        self.assertEqual(req.call_args.kwargs["timeout"], (3.05, 8))
        self.assertTrue(response.closed)
        for response in [MockResponse({}, 302), MockResponse({"x": "x" * 70000})]:
            with patch("central_auth.oidc.requests.request", return_value=response):
                with self.assertRaises(oidc.AuthenticationFailed):
                    oidc.discovery(oidc.get_config())
            self.assertTrue(response.closed)


@override_settings(**SETTINGS)
class IdentityTests(TestCase):
    def test_stable_subject_issuer_not_email_and_unusable_password(self):
        User = get_user_model()
        original = User.objects.create_user(username="existing", email="alice@example.test", password="known")
        user = resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "alice")
        self.assertNotEqual(user.pk, original.pk)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(user.email, "")
        self.assertEqual(resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "alice").pk, user.pk)
        self.assertNotEqual(resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "Alice").pk, user.pk)
        self.assertNotEqual(resolve_identity("https://other.example.test", "alice").pk, user.pk)

    def test_explicit_link_only_and_conflicts(self):
        User = get_user_model()
        first = User.objects.create_user(username="first", password="known")
        second = User.objects.create_user(username="second", password="known")
        self.assertEqual(resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "alice", first), first)
        self.assertEqual(resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "alice", first), first)
        with self.assertRaises(oidc.AuthenticationFailed):
            resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "alice", second)
        with self.assertRaises(oidc.AuthenticationFailed):
            resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "bob", first)
        self.assertEqual(CentralIdentity.objects.count(), 1)

    def test_inactive_accounts_rejected(self):
        user = resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "alice")
        user.is_active = False
        user.save(update_fields=["is_active"])
        with self.assertRaises(oidc.AuthenticationFailed):
            resolve_identity(SETTINGS["CENTRAL_AUTH_ISSUER"], "alice")


@override_settings(**SETTINGS)
class EndpointTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.metadata_patcher = patch("central_auth.oidc.discovery", return_value=METADATA)
        self.metadata_patcher.start()
        self.addCleanup(self.metadata_patcher.stop)

    def csrf(self):
        response = self.client.get(BASE + "csrf/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cookies["csrftoken"]["httponly"])
        return response.json()["csrfToken"]

    def start(self):
        response = self.client.get(BASE + "start/?redirect_uri=https://evil.test/cb")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Cache-Control"], "no-store, max-age=0")
        params = parse_qs(urlsplit(response["Location"]).query)
        self.assertEqual(params["redirect_uri"], [SETTINGS["CENTRAL_AUTH_REDIRECT_URI"]])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        attempt = AuthorizationAttempt.objects.get()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(attempt.verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(params["code_challenge"], [challenge])
        return params["state"][0], attempt

    def callback_success(self, state, attempt, subject="subject-1"):
        token = id_token(attempt.nonce, sub=subject)
        with patch("central_auth.oidc._response_json", side_effect=[{"id_token": token}, {"keys": [PUBLIC_JWK]}]):
            return self.client.get(BASE + "callback/", {"state": state, "code": "provider-code"})

    def test_login_callback_and_csrf_protected_one_use_completion(self):
        csrf_token = self.csrf()
        state, attempt = self.start()
        response = self.callback_success(state, attempt)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], SETTINGS["CENTRAL_AUTH_SUCCESS_URL"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertNotIn("code", response["Location"])
        self.assertEqual(self.client.post(BASE + "complete/").status_code, 403)
        result = self.client.post(BASE + "complete/", HTTP_X_CSRFTOKEN=csrf_token)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(set(result.json()), {"access", "refresh"})
        self.assertEqual(result["Cache-Control"], "no-store, max-age=0")
        self.assertEqual(self.client.post(BASE + "complete/", HTTP_X_CSRFTOKEN=csrf_token).status_code, 400)
        self.assertEqual(self.client.get(BASE + "callback/", {"state": state, "code": "provider-code"}).status_code, 400)

    def test_bad_duplicate_state_other_browser_and_expiry(self):
        state, attempt = self.start()
        self.assertEqual(self.client.get(BASE + "callback/", {"state": "wrong", "code": "x"}).status_code, 400)
        self.assertEqual(self.client.get(BASE + "callback/?state=x&state=y&code=x").status_code, 400)
        outsider = Client()
        self.assertEqual(outsider.get(BASE + "callback/", {"state": state, "code": "x"}).status_code, 400)
        attempt.expires_at = timezone.now() - timedelta(seconds=1)
        attempt.save(update_fields=["expires_at"])
        self.assertEqual(self.client.get(BASE + "callback/", {"state": state, "code": "x"}).status_code, 400)

    def test_provider_error_consumes_attempt(self):
        state, attempt = self.start()
        response = self.client.get(BASE + "callback/", {"state": state, "error": "access_denied"})
        self.assertEqual(response.status_code, 400)
        attempt.refresh_from_db()
        self.assertIsNotNone(attempt.consumed_at)
        self.assertEqual(self.client.get(BASE + "callback/", {"state": state, "code": "x"}).status_code, 400)

    def test_missing_id_token_and_token_exchange_failure_do_not_authenticate(self):
        state, _ = self.start()
        with patch("central_auth.oidc._response_json", return_value={"access_token": "untrusted"}):
            response = self.client.get(BASE + "callback/", {"state": state, "code": "provider-code"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CentralIdentity.objects.count(), 0)
        self.assertEqual(Completion.objects.count(), 0)

    def test_expired_completion_and_disabled_user_do_not_issue_tokens(self):
        csrf_token = self.csrf()
        state, attempt = self.start()
        self.assertEqual(self.callback_success(state, attempt).status_code, 302)
        completion = Completion.objects.get()
        completion.expires_at = timezone.now() - timedelta(seconds=1)
        completion.save(update_fields=["expires_at"])
        self.assertEqual(self.client.post(BASE + "complete/", HTTP_X_CSRFTOKEN=csrf_token).status_code, 400)
        AuthorizationAttempt.objects.all().delete()
        state, attempt = self.start()
        self.assertEqual(self.callback_success(state, attempt).status_code, 302)
        user = CentralIdentity.objects.get().user
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.assertEqual(self.client.post(BASE + "complete/", HTTP_X_CSRFTOKEN=csrf_token).status_code, 400)

    def test_bad_signature_consumes_attempt_and_creates_no_user(self):
        state, attempt = self.start()
        token = id_token(attempt.nonce, key=OTHER_KEY)
        with patch("central_auth.oidc._response_json", side_effect=[{"id_token": token}, {"keys": [PUBLIC_JWK]}]):
            response = self.client.get(BASE + "callback/", {"state": state, "code": "provider-code"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CentralIdentity.objects.count(), 0)
        self.assertEqual(Completion.objects.count(), 0)
        self.assertEqual(self.client.get(BASE + "callback/", {"state": state, "code": "provider-code"}).status_code, 400)

    def test_link_requires_csrf_and_bearer_and_never_issues_tokens(self):
        user = get_user_model().objects.create_user(username="linked", password="x")
        jwt_token = str(RefreshToken.for_user(user).access_token)
        csrf_token = self.csrf()
        self.assertEqual(self.client.post(BASE + "link/start/", HTTP_AUTHORIZATION="Bearer " + jwt_token).status_code, 403)
        self.assertEqual(self.client.post(BASE + "link/start/", HTTP_X_CSRFTOKEN=csrf_token).status_code, 401)
        self.assertEqual(self.client.post(BASE + "link/start/", HTTP_X_CSRFTOKEN=csrf_token,
                                          HTTP_AUTHORIZATION="Bearer invalid").status_code, 401)
        self.assertEqual(self.client.post(BASE + "link/start/", HTTP_X_CSRFTOKEN=csrf_token,
                                          HTTP_AUTHORIZATION="Bearer too many tokens").status_code, 401)
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.assertEqual(self.client.post(BASE + "link/start/", HTTP_X_CSRFTOKEN=csrf_token,
                                          HTTP_AUTHORIZATION="Bearer " + jwt_token).status_code, 401)
        user.is_active = True
        user.save(update_fields=["is_active"])
        response = self.client.post(BASE + "link/start/", HTTP_X_CSRFTOKEN=csrf_token,
                                    HTTP_AUTHORIZATION="Bearer " + jwt_token)
        self.assertEqual(response.status_code, 302)
        state = parse_qs(urlsplit(response["Location"]).query)["state"][0]
        attempt = AuthorizationAttempt.objects.get()
        self.assertEqual(self.callback_success(state, attempt).status_code, 302)
        result = self.client.post(BASE + "complete/", HTTP_X_CSRFTOKEN=csrf_token)
        self.assertEqual(result.json(), {"linked": True})
        self.assertEqual(CentralIdentity.objects.get().user, user)
