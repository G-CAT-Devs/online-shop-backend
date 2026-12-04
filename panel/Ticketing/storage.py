"""Private storage for new ticket uploads and access to legacy attachments.

Ticket files must not be stored in MEDIA_ROOT or the default public S3 bucket.
The name prefix distinguishes new private files from legacy names already stored
by the configured default storage. Existing public files require an operational
migration and access-policy change; moving only new uploads cannot protect them.
"""

from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.storage import FileSystemStorage, default_storage

PRIVATE_NAME_PREFIX = "_private_ticket_v1/"


def private_attachment_storage():
    """Use a non-media directory that can be shared by all application workers."""
    location = Path(
        getattr(settings, "TICKET_ATTACHMENT_PRIVATE_ROOT", settings.BASE_DIR / "private_tickets")
    ).resolve()
    media_root = getattr(settings, "MEDIA_ROOT", None)
    if media_root and location.is_relative_to(Path(media_root).resolve()):
        raise ImproperlyConfigured("Private ticket storage must be outside MEDIA_ROOT.")
    # MEDIA_ROOT may not be the actual root if a custom local storage is used.
    if isinstance(default_storage, FileSystemStorage):
        default_root = Path(default_storage.location).resolve()
        if location.is_relative_to(default_root):
            raise ImproperlyConfigured("Private ticket storage must be outside public storage.")
    return FileSystemStorage(
        location=location,
        file_permissions_mode=0o600,
        directory_permissions_mode=0o700,
    )


def save_private_attachment(file):
    """Save under an unguessable filename, not the user-supplied path."""
    suffix = Path(file.name or "").suffix.lower()
    if not (suffix.startswith(".") and suffix[1:].isascii() and suffix[1:].isalnum()):
        suffix = ""
    if len(suffix) > 10:
        suffix = ""
    name = private_attachment_storage().save(f"{uuid4().hex}{suffix}", file)
    return PRIVATE_NAME_PREFIX + name


def delete_private_attachment(name):
    if name.startswith(PRIVATE_NAME_PREFIX):
        private_attachment_storage().delete(name[len(PRIVATE_NAME_PREFIX) :])


def open_attachment(attachment):
    """Open private uploads or legacy files through their original storage."""
    name = attachment.file.name
    if name.startswith(PRIVATE_NAME_PREFIX):
        return private_attachment_storage().open(name[len(PRIVATE_NAME_PREFIX) :], "rb")
    return attachment.file.open("rb")
