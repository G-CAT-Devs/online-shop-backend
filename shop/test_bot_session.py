from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import UserProfile

User = get_user_model()

BOT_TOKEN = "test-bot-service-token-0123456789abcdef"


@override_settings(SHOP_BOT_SERVICE_TOKEN=BOT_TOKEN)
class BotSessionTests(TestCase):
    """The service-token endpoint and bot-login must agree on one account."""

    def setUp(self):
        self.client = APIClient()

    def bot_session(self, telegram_id=777000111, **extra):
        headers = {"HTTP_X_BOT_TOKEN": BOT_TOKEN}
        headers.update(extra)
        return self.client.post(
            "/api/v1/bot/session/", {"telegram_id": telegram_id}, format="json", **headers
        )

    def test_requires_the_service_token(self):
        response = self.client.post(
            "/api/v1/bot/session/", {"telegram_id": 777000111}, format="json"
        )
        self.assertEqual(response.status_code, 401)
        self.assertFalse(UserProfile.objects.exists())

    def test_provisions_one_profile_backed_account(self):
        first = self.bot_session()
        second = self.bot_session()

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["data"]["user"]["id"], second.json()["data"]["user"]["id"])
        self.assertEqual(first.json()["data"]["user"]["created"], True)
        self.assertEqual(second.json()["data"]["user"]["created"], False)
        profile = UserProfile.objects.get(telegram_id=777000111)
        self.assertEqual(profile.user_id, first.json()["data"]["user"]["id"])
        self.assertFalse(profile.user.has_usable_password())

    def test_adopts_the_legacy_tg_account_instead_of_duplicating_it(self):
        legacy = User.objects.create_user(username="tg_777000111", password=None)
        legacy.set_unusable_password()
        legacy.save()

        response = self.bot_session()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["user"]["id"], legacy.pk)
        self.assertEqual(UserProfile.objects.get(telegram_id=777000111).user_id, legacy.pk)
        self.assertEqual(User.objects.filter(username="tg_777000111").count(), 1)

    def test_reuses_an_account_provisioned_by_bot_login(self):
        user = User(username="tg_from_bot_login")
        user.set_unusable_password()
        user.save()
        UserProfile.objects.create(user=user, telegram_id=777000111)

        response = self.bot_session()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["user"]["id"], user.pk)
        self.assertEqual(UserProfile.objects.filter(telegram_id=777000111).count(), 1)

    def test_inactive_user_is_never_issued_tokens(self):
        user = User.objects.create_user(username="disabled", is_active=False)
        UserProfile.objects.create(user=user, telegram_id=777000111)

        self.assertEqual(self.bot_session().status_code, 401)

    def test_never_adopts_a_legacy_account_with_a_usable_password(self):
        # A web account that happens to be named tg_<id> must not be taken over.
        owner = User.objects.create_user(username="tg_777000111", password="secret-pass-123")

        response = self.bot_session()

        self.assertEqual(response.status_code, 409)
        self.assertFalse(UserProfile.objects.filter(telegram_id=777000111).exists())
        owner.refresh_from_db()
        self.assertTrue(owner.has_usable_password())

    def test_rejects_non_integer_ids_like_bot_login(self):
        for bad in (True, 1.5, "777000111", 0, -5, 2**63):
            with self.subTest(bad=repr(bad)):
                response = self.client.post(
                    "/api/v1/bot/session/",
                    {"telegram_id": bad},
                    format="json",
                    HTTP_X_BOT_TOKEN=BOT_TOKEN,
                )
                self.assertEqual(response.status_code, 400)
        self.assertFalse(UserProfile.objects.exists())
