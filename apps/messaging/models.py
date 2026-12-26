"""Message templates and messages (backend.md section 2). Campaigns come with later tasks."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.models import Channel

from .render import MergeError, check


class Template(models.Model):
    class Category(models.TextChoices):
        MARKETING = "marketing", "Marketing"
        VISITOR = "visitor", "To a chat visitor"
        CONFIRMATION = "confirmation", "Confirmation"
        STAFF = "staff", "Staff alert"

    class Key(models.TextChoices):
        """The templates the portal itself sends."""

        LEAD_ALERT_SMS = "lead_alert_sms", "New lead alert, text"
        LEAD_ALERT_EMAIL = "lead_alert_email", "New lead alert, email"
        SMS_CONFIRM = "sms_confirm", "Offers: reply YES"
        SMS_SIGNED_UP = "sms_signed_up", "Offers: signed up"
        STOP_ACK = "stop_ack", "Opt-out acknowledgement"
        EMAIL_CONFIRM = "email_confirm", "Offers: confirm email"
        VISITOR_QUOTE = "visitor_quote", "Quote request received"

    name = models.CharField(max_length=100, unique=True)
    # Null, not blank, for a template of one's own, so that only the system ones must differ.
    system_key = models.CharField(  # noqa: DJ001
        "used by the portal as",
        max_length=30,
        choices=Key,
        null=True,
        blank=True,
        unique=True,
        editable=False,
    )
    channel = models.CharField(max_length=5, choices=Channel)
    category = models.CharField(max_length=12, choices=Category)
    subject = models.CharField(max_length=150, blank=True, help_text="Email only.")
    body = models.TextField(
        max_length=2000, help_text="Fields such as {first_name|there} are filled in when sent."
    )
    updated_at = models.DateTimeField("saved at", auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="saved by",
    )

    class Meta:
        verbose_name = "message template"
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def admin_only(self):
        """System and visitor templates: what the portal and the public chat send."""
        return self.system_key is not None or self.category != self.Category.MARKETING

    def clean(self):
        # A browser posts CR LF, which would count as two characters of a text.
        self.body = self.body.replace("\r\n", "\n")
        errors = {}
        if self.channel == Channel.EMAIL and not self.subject.strip():
            errors["subject"] = "An email needs a subject."
        if self.channel == Channel.SMS and self.subject:
            errors["subject"] = "A text message has no subject."
        for field in ("subject", "body"):
            try:
                check(getattr(self, field))
            except MergeError as error:
                errors.setdefault(field, str(error))
        if errors:
            raise ValidationError(errors)


class Message(models.Model):
    """One text or email to one address. Made by send.queue only; the send gate passes each."""

    class Category(models.TextChoices):
        MARKETING = "marketing", "Marketing"
        VISITOR = "visitor", "To a chat visitor"
        CONFIRMATION = "confirmation", "Confirmation"
        STAFF = "staff", "Staff alert"
        TEST = "test", "Test"

    class Status(models.TextChoices):
        QUEUED = "queued", "Waiting"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        FAILED = "failed", "Failed"
        BOUNCED = "bounced", "Bounced"
        UNKNOWN = "unknown", "Unknown"
        BLOCKED = "blocked", "Blocked"

    channel = models.CharField(max_length=5, choices=Channel)
    category = models.CharField(max_length=12, choices=Category)
    system_key = models.CharField(max_length=30, blank=True)  # the template it was made from
    to_address = models.CharField("to", max_length=254)
    from_address = models.CharField("from", max_length=254, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField(blank=True)
    segments = models.PositiveSmallIntegerField(default=0)  # texts only
    status = models.CharField(max_length=9, choices=Status, default=Status.QUEUED)
    reason = models.CharField(max_length=60, blank=True)  # why blocked or failed
    provider = models.CharField(max_length=10, blank=True)
    provider_id = models.CharField(max_length=100, blank=True)
    idempotency_key = models.CharField(max_length=400, unique=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    not_before = models.DateTimeField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField("sent", null=True, blank=True)
    delivered_at = models.DateTimeField("delivered", null=True, blank=True)
    created_at = models.DateTimeField("added", auto_now_add=True)
    contact = models.ForeignKey(
        "contacts.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # The website chat that caused it. The gate reads that chat's quote box.
    chat_session = models.ForeignKey(
        "chat.ChatSession", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_id"],
                condition=~models.Q(provider_id=""),
                name="message_provider_id",
            )
        ]
        indexes = [
            models.Index(
                fields=["channel", "to_address", "category", "claimed_at"], name="message_address"
            ),
            models.Index(fields=["status", "not_before"], name="message_status"),
        ]

    def __str__(self):
        return f"{self.get_category_display()} to {self.to_address}: {self.status}"


class FakeCall(models.Model):
    """What the fake provider was asked to send. In the database, so that tests see a worker's."""

    message_id = models.BigIntegerField()
    channel = models.CharField(max_length=5, choices=Channel)
    to = models.CharField(max_length=254)
    body = models.TextField(blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.channel} {self.to}"
