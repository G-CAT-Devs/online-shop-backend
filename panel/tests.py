import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from billing.models import DiscountCode
from panel.Ticketing.models import Attachment, Message, Ticket, TicketType
from panel.Ticketing.storage import PRIVATE_NAME_PREFIX, open_attachment
from panel.Ticketing.validators import validate_attachment_extension

User = get_user_model()


class PanelBillingAndTicketingTestCase(APITestCase):
    def setUp(self):
        # Create users
        self.admin_user = User.objects.create_superuser(
            username="adminuser", email="admin@example.com", password="adminpassword123"
        )
        self.regular_user = User.objects.create_user(
            username="regularuser", email="user@example.com", password="userpassword123"
        )

        # Create a ticket type
        self.ticket_type = TicketType.objects.create(name="Technical Support")

        # Create a ticket owned by regular_user
        self.ticket = Ticket.objects.create(
            user=self.regular_user,
            title="Service Downtime issue",
            ticket_type=self.ticket_type,
            priority=Ticket.Priority.HIGH,
            status=Ticket.Status.OPEN,
        )

        # Dashboard URLs (User facing)
        self.user_ticket_list_url = reverse("ticket-list")
        self.user_ticket_detail_url = reverse("ticket-detail", kwargs={"id": self.ticket.id})
        self.user_messages_url = reverse(
            "ticket-messages-list-create", kwargs={"id": self.ticket.id}
        )

        # Staff URLs (Admin facing)
        self.staff_ticket_list_url = reverse("staff-ticket-list")
        self.staff_ticket_detail_url = reverse("staff-ticket-detail", kwargs={"id": self.ticket.id})
        self.staff_messages_url = reverse("staff-ticket-messages", kwargs={"id": self.ticket.id})
        self.staff_discount_list_url = reverse("staff-discount-list")

    # --- Ticketing Tests ---

    def test_regular_user_can_create_ticket(self):
        self.client.force_authenticate(user=self.regular_user)
        response = self.client.post(
            self.user_ticket_list_url,
            {
                "title": "Cannot login on mobile app",
                "ticket_type": self.ticket_type.id,
                "priority": Ticket.Priority.MEDIUM,
                "text": "I get a timeout error on my mobile application.",
            },
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        json_data = response.json()
        self.assertTrue(json_data["status"])
        self.assertEqual(json_data["data"]["title"], "Cannot login on mobile app")

    def test_regular_user_can_post_message(self):
        self.client.force_authenticate(user=self.regular_user)
        response = self.client.post(
            self.user_messages_url, {"text": "Any updates on this downtime?"}
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        # Verify message count in database
        self.assertEqual(Message.objects.filter(ticket=self.ticket).count(), 1)

    def test_regular_user_cannot_upload_disallowed_ticket_attachment_extension(self):
        self.client.force_authenticate(user=self.regular_user)
        upload = SimpleUploadedFile(
            "malware.exe", b"not really an executable", content_type="application/octet-stream"
        )
        response = self.client.post(
            self.user_messages_url,
            {"text": "Please check this attachment.", "attachments": [upload]},
            format="multipart",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Attachment.objects.count(), 0)

    def test_ticket_attachment_validator_blocks_executable_extensions_with_code(self):
        upload = SimpleUploadedFile(
            "deploy.cmd", b"not really a command", content_type="application/octet-stream"
        )

        with self.assertRaisesMessage(
            Exception,
            "Files with the .cmd extension are not allowed.",
        ) as exc:
            validate_attachment_extension(upload)

        self.assertEqual(exc.exception.get_codes(), ["blocked_attachment_extension"])

    def test_staff_can_view_all_tickets_and_update(self):
        self.client.force_authenticate(user=self.admin_user)

        # View tickets list
        response = self.client.get(self.staff_ticket_list_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        # Update ticket status/priority
        response = self.client.patch(
            self.staff_ticket_detail_url,
            {"status": Ticket.Status.IN_PROGRESS, "priority": Ticket.Priority.URGENT},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        # Verify changes in DB
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.Status.IN_PROGRESS)
        self.assertEqual(self.ticket.priority, Ticket.Priority.URGENT)

    def test_staff_can_reply_to_ticket(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post(
            self.staff_messages_url, {"text": "We are investigating the database cluster now."}
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        # Verify status automatically changed to answered
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Ticket.Status.ANSWERED)

    # --- Discount Code Tests ---

    def test_staff_can_create_discount_code(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post(
            self.staff_discount_list_url,
            {
                "code": "SUMMER50",
                "percent": 50,
                "max_usage": 100,
                "expiration_date": (timezone.now() + timezone.timedelta(days=30)).isoformat(),
                "description": "Summer sale discount",
                "is_active": True,
            },
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        # Verify discount code created in DB
        self.assertTrue(DiscountCode.objects.filter(code="SUMMER50").exists())
        discount = DiscountCode.objects.get(code="SUMMER50")
        self.assertTrue(discount.is_valid)

    def test_regular_user_cannot_create_discount_code(self):
        self.client.force_authenticate(user=self.regular_user)
        response = self.client.post(
            self.staff_discount_list_url, {"code": "WINTER20", "percent": 20}
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class PrivateTicketAttachmentTests(TransactionTestCase):
    """TransactionTestCase: streaming/error responses can close the connection.

    Inside TestCase's atomic wrapper a closed PostgreSQL connection breaks every
    following test in the class, so these connection-sensitive tests avoid it.
    """

    def setUp(self):
        self.client = APIClient()
        self.storage_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage_dir.cleanup)
        self.root = Path(self.storage_dir.name)
        self.override = override_settings(
            MEDIA_ROOT=str(self.root / "media"),
            TICKET_ATTACHMENT_PRIVATE_ROOT=str(self.root / "private"),
        )
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.owner = User.objects.create_user(username="owner", password="password")
        self.other = User.objects.create_user(username="other", password="password")
        self.staff = User.objects.create_user(username="support", password="password", is_staff=True)
        ticket = Ticket.objects.create(user=self.owner, title="Private")
        self.message = Message.objects.create(ticket=ticket, sender=self.owner, text="Help")
        self.attachment = Attachment.objects.create(
            message=self.message,
            file=SimpleUploadedFile("customer-secret.txt", b"confidential"),
        )
        self.url = reverse("staff-ticket-attachment-download", kwargs={"id": self.attachment.id})

    def test_staff_can_download_via_authenticated_link(self):
        self.client.force_authenticate(self.staff)
        listing = self.client.get(reverse("staff-ticket-messages", kwargs={"id": self.message.ticket_id}))
        file_url = listing.json()["data"]["results"][0]["attachments"][0]["file"]
        self.assertEqual(urlparse(file_url).path, self.url)
        self.assertNotIn(self.attachment.file.name, file_url)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"confidential")
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        response.close()

    def test_staff_download_requires_staff_and_authentication(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        for user in (self.owner, self.other):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_staff_download_accepts_admin_session_in_production(self):
        with override_settings(DEBUG=False):
            self.client.force_login(self.staff)
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"confidential")
        response.close()

    def test_new_storage_path_is_random_and_outside_media(self):
        name = self.attachment.file.name
        self.assertTrue(name.startswith(PRIVATE_NAME_PREFIX))
        self.assertNotIn("customer-secret", name)
        self.assertFalse((self.root / "media" / name).exists())
        self.assertTrue((self.root / "private" / name[len(PRIVATE_NAME_PREFIX):]).is_file())
        with open_attachment(self.attachment) as stream:
            self.assertEqual(stream.read(), b"confidential")

    def test_private_root_cannot_be_under_media(self):
        with override_settings(TICKET_ATTACHMENT_PRIVATE_ROOT=str(self.root / "media" / "nested")):
            with self.assertRaises(ImproperlyConfigured):
                Attachment.objects.create(
                    message=self.message, file=SimpleUploadedFile("file.txt", b"secret")
                )

    def test_unsaved_file_cleanup_on_database_failure(self):
        with patch("django.db.models.Model.save", side_effect=IntegrityError("failure")):
            with self.assertRaises(IntegrityError):
                Attachment.objects.create(
                    message=self.message, file=SimpleUploadedFile("file.txt", b"secret")
                )
        files = list((self.root / "private").iterdir())
        self.assertEqual(len(files), 1)

    @patch("panel.Ticketing.views.open_attachment")
    def test_staff_storage_failure_does_not_disclose_path(self, open_file):
        self.client.force_authenticate(self.staff)
        open_file.side_effect = OSError("private/path and secret-token")
        with self.assertLogs("panel.Ticketing.views", level="ERROR") as captured:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private/path", response.content.decode())
        self.assertNotIn("secret-token", response.content.decode())
        self.assertNotIn("private/path", " ".join(captured.output))
        self.assertNotIn("secret-token", " ".join(captured.output))
