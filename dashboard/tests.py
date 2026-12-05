import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from panel.Ticketing.models import Attachment, Message, Ticket, TicketType

User = get_user_model()


class DashboardTicketSecurityTests(TransactionTestCase):
    """TransactionTestCase: streaming/error responses can close the connection.

    Inside TestCase's atomic wrapper a closed PostgreSQL connection breaks every
    following test in the class, so these connection-sensitive tests avoid it.
    """

    def setUp(self):
        self.client = APIClient()
        self.storage_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage_dir.cleanup)
        self.settings_override = override_settings(
            MEDIA_ROOT=str(Path(self.storage_dir.name) / "media"),
            TICKET_ATTACHMENT_PRIVATE_ROOT=str(Path(self.storage_dir.name) / "private"),
            USE_MINIO=False,
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.owner = User.objects.create_user(username="ticket-owner", password="password")
        self.other = User.objects.create_user(username="other-owner", password="password")
        self.staff = User.objects.create_user(
            username="support-staff", password="password", is_staff=True
        )
        self.ticket_type = TicketType.objects.create(name="Support")
        self.ticket = Ticket.objects.create(
            user=self.owner, title="Owner ticket", ticket_type=self.ticket_type
        )
        self.other_ticket = Ticket.objects.create(
            user=self.other, title="Other ticket", ticket_type=self.ticket_type
        )
        self.owner_message = Message.objects.create(
            ticket=self.ticket, sender=self.owner, text="Question"
        )
        self.staff_message = Message.objects.create(
            ticket=self.ticket, sender=self.staff, text="Support answer"
        )
        # A sender is not necessarily the ticket owner.  A transferred ticket or
        # staff-created reply must not grant access to somebody else's ticket.
        self.foreign_message = Message.objects.create(
            ticket=self.other_ticket, sender=self.owner, text="Foreign ticket message"
        )
        self.attachment = Attachment.objects.create(
            message=self.staff_message,
            file=SimpleUploadedFile("report.txt", b"support attachment"),
        )
        self.foreign_attachment = Attachment.objects.create(
            message=self.foreign_message,
            file=SimpleUploadedFile("other.txt", b"other attachment"),
        )

    def ticket_url(self, ticket):
        return reverse("ticket-detail", kwargs={"id": ticket.id})

    def message_list_url(self, ticket):
        return reverse("ticket-messages-list-create", kwargs={"id": ticket.id})

    def message_url(self, message):
        return reverse("message-detail-update-destroy", kwargs={"id": message.id})

    def attachment_url(self, attachment):
        return reverse("ticket-attachment-download", kwargs={"id": attachment.id})

    def test_owner_can_get_ticket_and_both_user_and_support_messages(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(self.ticket_url(self.ticket)).status_code, 200)
        self.assertEqual(self.client.get(self.message_url(self.owner_message)).status_code, 200)
        response = self.client.get(self.message_url(self.staff_message))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["text"], "Support answer")

    def test_foreign_ticket_and_messages_are_not_accessible_or_modified(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(self.ticket_url(self.other_ticket)).status_code, 404)
        self.assertEqual(self.client.get(self.message_list_url(self.other_ticket)).status_code, 404)
        self.assertEqual(self.client.get(self.message_url(self.foreign_message)).status_code, 404)
        self.assertEqual(
            self.client.post(self.message_list_url(self.other_ticket), {"text": "Intrusion"}).status_code,
            404,
        )
        close_url = reverse("ticket-set-status", kwargs={"id": self.other_ticket.id})
        self.assertEqual(self.client.patch(close_url, {"status": "closed"}).status_code, 404)
        self.other_ticket.refresh_from_db()
        self.assertNotEqual(self.other_ticket.status, Ticket.Status.CLOSED)
        self.assertFalse(Message.objects.filter(ticket=self.other_ticket, text="Intrusion").exists())

    def test_attachment_links_use_authorized_endpoint(self):
        self.client.force_authenticate(self.owner)
        response = self.client.get(self.message_list_url(self.ticket))
        self.assertEqual(response.status_code, 200)
        messages = response.json()["data"]["results"]
        support_message = next(item for item in messages if item["id"] == str(self.staff_message.id))
        attachment = support_message["attachments"][0]
        self.assertEqual(urlparse(attachment["file"]).path, self.attachment_url(self.attachment))
        self.assertNotIn(self.attachment.file.name, attachment["file"])
        self.assertEqual(attachment["file_type"], "document")

    def test_owner_can_download_support_attachment_with_safe_headers(self):
        self.client.force_authenticate(self.owner)
        response = self.client.get(self.attachment_url(self.attachment))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(response.streaming_content), b"support attachment")
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertTrue(response["Content-Disposition"].endswith('.txt"'))
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response["Cache-Control"])
        response.close()

    def test_unauthenticated_and_foreign_attachment_access_denied(self):
        self.assertEqual(self.client.get(self.attachment_url(self.attachment)).status_code, 401)
        self.client.force_authenticate(self.owner)
        # The owner sent this message, but it belongs to someone else's ticket.
        self.assertEqual(self.client.get(self.attachment_url(self.foreign_attachment)).status_code, 404)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.attachment_url(self.attachment)).status_code, 404)

    @patch("dashboard.Ticketing.views.open_attachment")
    def test_foreign_attachment_never_opens_storage(self, open_file):
        self.client.force_authenticate(self.other)
        response = self.client.get(self.attachment_url(self.attachment))
        self.assertEqual(response.status_code, 404)
        open_file.assert_not_called()

    @patch("dashboard.Ticketing.views.open_attachment")
    def test_storage_errors_do_not_expose_sensitive_details(self, open_file):
        self.client.force_authenticate(self.owner)
        open_file.side_effect = OSError("private/path and secret-token")
        with self.assertLogs("dashboard.Ticketing.views", level="ERROR") as captured:
            response = self.client.get(self.attachment_url(self.attachment))
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertNotIn("secret-token", response.content.decode())
        self.assertNotIn("private/path", response.content.decode())
        self.assertNotIn("secret-token", " ".join(captured.output))
        self.assertNotIn("private/path", " ".join(captured.output))

    @patch("dashboard.Ticketing.views.open_attachment", side_effect=FileNotFoundError("private/path"))
    def test_missing_attachment_does_not_expose_path(self, open_file):
        self.client.force_authenticate(self.owner)
        response = self.client.get(self.attachment_url(self.attachment))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertNotIn("private/path", response.content.decode())

    def test_new_ticket_upload_is_private_and_remains_downloadable(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            reverse("ticket-list"),
            {
                "title": "New ticket",
                "ticket_type": str(self.ticket_type.id),
                "text": "Initial message",
                "attachments": [SimpleUploadedFile("private-report.txt", b"new file")],
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        ticket = Ticket.objects.get(id=response.json()["data"]["id"])
        attachment = Attachment.objects.get(message__ticket=ticket)
        self.assertNotIn("private-report", attachment.file.name)
        self.assertFalse(any((Path(self.storage_dir.name) / "media").rglob("*.*")))
        response = self.client.get(self.attachment_url(attachment))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"new file")
        response.close()

    def test_reply_attachment_is_private_and_remains_downloadable(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            self.message_list_url(self.ticket),
            {
                "text": "A reply",
                "attachments": [SimpleUploadedFile("reply.txt", b"reply file")],
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        attachment = Attachment.objects.get(message__text="A reply")
        self.assertNotIn("reply.txt", attachment.file.name)
        self.assertFalse(any((Path(self.storage_dir.name) / "media").rglob("*.*")))
        response = self.client.get(self.attachment_url(attachment))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(response.streaming_content), b"reply file")
        response.close()

    def test_legacy_attachment_remains_downloadable_through_the_authorized_route(self):
        self.client.force_authenticate(self.owner)
        # Simulate the name and default-storage location of an existing attachment.
        legacy_name = default_storage.save("ticket_attachments/old.txt", ContentFile(b"legacy"))
        attachment = Attachment.objects.create(message=self.owner_message, file=legacy_name)
        response = self.client.get(self.attachment_url(attachment))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(response.streaming_content), b"legacy")
        response.close()

    def test_reply_upload_validations_apply_before_creating_message(self):
        self.client.force_authenticate(self.owner)
        original_count = Message.objects.filter(ticket=self.ticket).count()
        response = self.client.post(
            self.message_list_url(self.ticket),
            {
                "text": "Bad upload",
                "attachments": [SimpleUploadedFile("danger.exe", b"danger")],
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Message.objects.filter(ticket=self.ticket).count(), original_count)
