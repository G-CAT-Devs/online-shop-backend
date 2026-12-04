from django import forms
from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from .Feedback.models import Feedback
from .Notification.models import Notification
from .Ticketing.models import Attachment, Message, Ticket, TicketType


class AttachmentAdminForm(forms.ModelForm):
    class Meta:
        model = Attachment
        fields = "__all__"
        # Never render the FieldFile URL, which uses the public default storage.
        widgets = {"file": forms.FileInput}


class AttachmentInline(admin.TabularInline):
    model = Attachment
    form = AttachmentAdminForm
    fields = ["file", "download"]
    readonly_fields = ["download"]
    extra = 0

    @admin.display(description="Current attachment")
    def download(self, obj):
        if not obj.pk or not obj.file:
            return "—"
        url = reverse("staff-ticket-attachment-download", kwargs={"id": obj.pk})
        return format_html('<a href="{}">Download</a>', url)


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    inlines = [AttachmentInline]
    list_display = ["ticket", "sender", "seen", "created_at"]
    search_fields = ["text", "sender__username", "ticket__title"]
    list_filter = ["seen", "created_at"]


admin.site.register(TicketType)
admin.site.register(Ticket)
admin.site.register(Notification)
admin.site.register(Feedback)
