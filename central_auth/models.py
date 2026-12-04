from django.conf import settings
from django.db import models


class CentralIdentity(models.Model):
    """An exact, case-sensitive issuer + subject identity, never an email match."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    issuer = models.CharField(max_length=500)
    subject = models.CharField(max_length=255)
    # Hex digests avoid database-dependent case-insensitive text collations.
    identity_key = models.CharField(max_length=64, unique=True)
    issuer_key = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("user", "issuer_key"), name="central_auth_one_identity_per_issuer"),
        ]


class AuthorizationAttempt(models.Model):
    state_hash = models.CharField(max_length=64, unique=True)
    browser_hash = models.CharField(max_length=64)
    verifier = models.CharField(max_length=128)
    nonce = models.CharField(max_length=128)
    linking_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE
    )
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)


class Completion(models.Model):
    ticket_hash = models.CharField(max_length=64, unique=True)
    browser_hash = models.CharField(max_length=64)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    is_link = models.BooleanField(default=False)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
