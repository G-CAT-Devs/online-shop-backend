from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _

from .validators import profile_picture_validator, username_validator


class User(AbstractUser):
    username = models.CharField(
        _("username"),
        max_length=150,
        unique=True,
        help_text=_("Required. 150 characters or fewer. Letters, digits and -/_ only."),
        validators=[username_validator],
        error_messages={
            "unique": _("A user with that username already exists."),
        },
    )

    profile_image = models.ImageField(
        upload_to="profile_pics/", null=True, blank=True, validators=[profile_picture_validator]
    )

    def __str__(self):
        return self.username


class UserProfile(models.Model):
    """Telegram identity attached to a shop account (issue #26).

    One profile per user; ``telegram_id`` is globally unique so the same
    Telegram account always resolves to the same shop user. Users without a
    Telegram identity simply have no profile (or a profile with a null
    ``telegram_id``).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    telegram_id = models.BigIntegerField(unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("user profile")
        verbose_name_plural = _("user profiles")

    def __str__(self):
        return f"Profile({self.user_id}, telegram_id={self.telegram_id})"
