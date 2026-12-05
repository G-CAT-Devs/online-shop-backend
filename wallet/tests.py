from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from wallet.models import WalletTransaction
from wallet.services import WalletError, adjust_balance, get_wallet


@override_settings(ALLOWED_HOSTS=["testserver"])
class WalletServiceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="wallet-owner")
        self.staff = get_user_model().objects.create_user(username="wallet-staff", is_staff=True)
        self.wallet = get_wallet(self.user)

    def test_deposit_and_withdraw_update_balance_and_ledger(self):
        adjust_balance(
            wallet=self.wallet, amount=Decimal("100.00"), kind="deposit", actor=self.staff
        )
        adjust_balance(
            wallet=self.wallet, amount=Decimal("-30.00"), kind="purchase", actor=self.staff
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("70.00"))
        self.assertEqual(
            list(self.wallet.transactions.order_by("created_at").values_list("balance_after", flat=True)),
            [Decimal("100.00"), Decimal("70.00")],
        )

    def test_withdrawal_cannot_go_negative(self):
        adjust_balance(wallet=self.wallet, amount=Decimal("5.00"), kind="deposit", actor=self.staff)
        with self.assertRaises(WalletError):
            adjust_balance(
                wallet=self.wallet, amount=Decimal("-5.01"), kind="purchase", actor=self.staff
            )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))
        self.assertEqual(self.wallet.transactions.count(), 1)

    def test_invalid_amounts_are_rejected(self):
        for amount in (Decimal("0"), Decimal("1.001"), Decimal("NaN")):
            with self.subTest(amount=amount), self.assertRaises(WalletError):
                adjust_balance(wallet=self.wallet, amount=amount, kind="deposit", actor=self.staff)


@override_settings(ALLOWED_HOSTS=["testserver"])
class WalletAPITests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="api-owner")
        self.other = get_user_model().objects.create_user(username="api-other")
        self.staff = get_user_model().objects.create_user(username="api-staff", is_staff=True)
        self.client = APIClient()

    def test_user_sees_only_own_wallet(self):
        get_wallet(self.user)
        get_wallet(self.other)
        self.client.force_authenticate(self.user)
        response = self.client.get("/api/v1/wallet/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["user"], self.user.pk)

    def test_anonymous_is_rejected(self):
        self.assertIn(self.client.get("/api/v1/wallet/").status_code, (401, 403))

    def test_staff_can_adjust_and_user_cannot(self):
        wallet = get_wallet(self.user)
        url = f"/api/v1/wallet/staff/{wallet.pk}/adjust/"
        payload = {"amount": "25.00", "kind": "deposit", "note": "manual top-up"}
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 403)
        self.client.force_authenticate(self.staff)
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, 201)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal("25.00"))
        self.assertEqual(WalletTransaction.objects.get().note, "manual top-up")

    def test_staff_overdraw_returns_400(self):
        wallet = get_wallet(self.user)
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            f"/api/v1/wallet/staff/{wallet.pk}/adjust/",
            {"amount": "-1.00", "kind": "withdrawal"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 0)
