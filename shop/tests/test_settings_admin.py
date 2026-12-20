"""The staff-editable display markup lives in ShopSetting and its admin form."""

from django.test import TestCase

from shop.admin import ShopSettingForm
from shop.models import ShopSetting


class DisplayMarkupAdminTests(TestCase):
    def test_the_default_row_is_seeded_at_20_percent(self):
        setting = ShopSetting.objects.get(key=ShopSetting.Key.DISPLAY_MARKUP_PERCENT)
        self.assertEqual(setting.value, "20")

    def test_admin_can_change_the_markup_percent(self):
        setting = ShopSetting.objects.get(key=ShopSetting.Key.DISPLAY_MARKUP_PERCENT)
        form = ShopSettingForm(
            data={"key": setting.key, "value": "15"}, instance=setting
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        setting.refresh_from_db()
        self.assertEqual(setting.value, "15")

    def test_a_blank_edit_keeps_the_saved_markup(self):
        setting = ShopSetting.objects.get(key=ShopSetting.Key.DISPLAY_MARKUP_PERCENT)
        form = ShopSettingForm(data={"key": setting.key, "value": ""}, instance=setting)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["value"], "20")

    def test_non_numeric_or_negative_markup_is_rejected(self):
        setting = ShopSetting.objects.get(key=ShopSetting.Key.DISPLAY_MARKUP_PERCENT)
        for bad in ("abc", "-5"):
            with self.subTest(value=bad):
                form = ShopSettingForm(
                    data={"key": setting.key, "value": bad}, instance=setting
                )
                self.assertFalse(form.is_valid())
                self.assertIn("value", form.errors)
