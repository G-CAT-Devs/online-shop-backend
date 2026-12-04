"""Map only verified (issuer, subject) identities; email is never used."""

import secrets

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from .models import CentralIdentity
from .oidc import AuthenticationFailed, digest


def keys(issuer, subject):
    # Length-prefixing makes the pair unambiguous. Digests preserve case-sensitive identity
    # even with a case-insensitive database collation.
    return digest(f"{len(issuer)}:{issuer}{subject}"), digest(issuer)


def resolve_identity(issuer, subject, linking_user=None):
    identity_key, issuer_key = keys(issuer, subject)
    try:
        with transaction.atomic():
            existing = CentralIdentity.objects.select_related("user").filter(identity_key=identity_key).first()
            if existing:
                if (existing.issuer != issuer or existing.subject != subject
                        or (linking_user is not None and existing.user_id != linking_user.pk)
                        or not existing.user.is_active):
                    raise AuthenticationFailed
                return existing.user
            if linking_user is not None:
                if not linking_user.is_active or CentralIdentity.objects.filter(
                    user=linking_user, issuer_key=issuer_key
                ).exists():
                    raise AuthenticationFailed
                user = linking_user
            else:
                user = get_user_model().objects.create_user(
                    username="central_" + secrets.token_hex(16), password=None
                )
            CentralIdentity.objects.create(user=user, issuer=issuer, subject=subject,
                                           identity_key=identity_key, issuer_key=issuer_key)
            return user
    except IntegrityError:
        # A concurrent same-identity create may have won. The unique constraint protects
        # linking; only accept the winner if it matches the intended user.
        existing = CentralIdentity.objects.select_related("user").filter(identity_key=identity_key).first()
        if (existing and existing.issuer == issuer and existing.subject == subject
                and existing.user.is_active
                and (linking_user is None or linking_user.pk == existing.user_id)):
            return existing.user
        raise AuthenticationFailed from None
