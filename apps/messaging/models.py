"""Message templates, messages and campaigns (backend.md section 2)."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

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

    campaign = models.ForeignKey(
        "messaging.Campaign",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="messages",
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
            models.Index(fields=["campaign", "status"], name="message_campaign"),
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


class InboundQuerySet(models.QuerySet):
    def answers(self):
        """Replies a person wrote that count as an answer to us. A STOP is not one, and neither
        is an out-of-office, a START or HELP, or a reply staff read as a no."""
        return self.filter(keyword__in=("", "yes")).exclude(
            review_result=InboundMessage.Result.OPTED_OUT
        )

    def maybe_no(self):
        """Words that sound like "no" which nobody has yet called "not a no". Marking one dealt
        with is not that: offers to them wait."""
        undecided = ("", InboundMessage.Result.DONE)
        return self.filter(review_due__isnull=False, review_result__in=undecided)

    def waiting(self):
        """Answers nobody has dealt with yet. The YES that signs somebody up for offers needs no
        answer from us."""
        signed_up = models.Q(keyword="yes", reply_to__category=Message.Category.CONFIRMATION)
        return self.answers().filter(reviewed_at=None).exclude(signed_up)


class InboundMessage(models.Model):
    """One text or email somebody sent us (backend.md section 2)."""

    class Keyword(models.TextChoices):
        STOP = "stop", "Asked to stop"
        START = "start", "Asked to start again"
        HELP = "help", "Asked for help"
        YES = "yes", "Said yes"
        AUTO = "auto", "Automatic reply"

    class Result(models.TextChoices):
        OPTED_OUT = "opted_out", "Messages stopped"
        KEPT = "kept", "Not a no"
        DONE = "done", "Dealt with"

    channel = models.CharField(max_length=5, choices=Channel)
    from_address = models.CharField("from", max_length=254)
    to_address = models.CharField("to", max_length=254, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField("message", blank=True)
    provider = models.CharField(max_length=10, blank=True)
    provider_id = models.CharField(max_length=100, blank=True)
    keyword = models.CharField("kind", max_length=5, choices=Keyword, blank=True)
    contact = models.ForeignKey(
        "contacts.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # The last message we sent this address, when it was recent.
    reply_to = models.ForeignKey(
        Message, null=True, blank=True, on_delete=models.SET_NULL, related_name="replies"
    )
    # Set when the words sound like "no": somebody has to decide by then.
    review_due = models.DateField("decide by", null=True, blank=True)
    reviewed_at = models.DateTimeField("dealt with", null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    review_result = models.CharField("outcome", max_length=10, choices=Result, blank=True)
    received_at = models.DateTimeField("received", default=timezone.now)

    objects = InboundQuerySet.as_manager()

    class Meta:
        verbose_name = "reply"
        verbose_name_plural = "replies"
        ordering = ["-received_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_id"],
                condition=~models.Q(provider_id=""),
                name="inbound_provider_id",
            )
        ]
        indexes = [
            models.Index(fields=["from_address", "-received_at"], name="inbound_from"),
            models.Index(
                fields=["review_due"],
                condition=models.Q(review_due__isnull=False, reviewed_at__isnull=True),
                name="inbound_review",
            ),
        ]

    def __str__(self):
        return f"{self.get_channel_display()} from {self.from_address}"


class ProviderEvent(models.Model):
    """What a provider told us, kept before it is acted on, so that a failure is done again."""

    provider = models.CharField(max_length=10)
    event_key = models.CharField(max_length=64)  # sha256 of what arrived
    provider_id = models.CharField(max_length=100, blank=True)
    event_type = models.CharField(max_length=10)  # status or inbound
    payload = models.JSONField()
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "event_key"], name="providerevent_key")
        ]
        indexes = [models.Index(fields=["provider_id"], name="providerevent_provider_id")]

    def __str__(self):
        return f"{self.provider} {self.event_type} {self.provider_id}"


class Campaign(models.Model):
    """One offer to a chosen audience. campaigns.py is the only thing that moves its status."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SCHEDULED = "scheduled", "Waiting to start"
        SENDING = "sending", "Sending"
        PAUSED = "paused", "Paused"
        DONE = "done", "Finished"
        CANCELLED = "cancelled", "Cancelled"

    name = models.CharField(max_length=100)
    channel = models.CharField("send by", max_length=5, choices=Channel)
    template = models.ForeignKey(  # where the wording started from
        Template, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    subject = models.CharField(max_length=150, blank=True)
    body = models.TextField("message", max_length=2000, blank=True)
    # {"everyone", "groups": [ids], "tags": [names], "source", "created_after", "created_before"}
    audience = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=9, choices=Status, default=Status.DRAFT, editable=False)
    scheduled_at = models.DateTimeField(null=True, blank=True, editable=False)
    started_at = models.DateTimeField(null=True, blank=True, editable=False)
    finished_at = models.DateTimeField(null=True, blank=True, editable=False)
    estimate = models.JSONField(default=dict, blank=True, editable=False)  # as approved
    created_at = models.DateTimeField("added", auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return self.name


class Recipient(models.Model):
    """One person of a campaign's audience, as it was when the campaign started."""

    class Status(models.TextChoices):
        PENDING = "pending", "Not queued yet"
        QUEUED = "queued", "Waiting to go"
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        FAILED = "failed", "Failed"
        BOUNCED = "bounced", "Bounced"
        UNKNOWN = "unknown", "Unknown"
        SKIPPED = "skipped", "Left out"

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="recipients")
    # Erasing a mailed contact means anonymising it.
    contact = models.ForeignKey("contacts.Contact", on_delete=models.PROTECT, related_name="+")
    address = models.CharField(max_length=254)
    context = models.JSONField(default=dict, blank=True)  # what the fields are filled with
    status = models.CharField(max_length=9, choices=Status, default=Status.PENDING)
    skip_reason = models.CharField(max_length=60, blank=True)
    message = models.OneToOneField(
        Message, null=True, blank=True, on_delete=models.SET_NULL, related_name="recipient"
    )
    replied_at = models.DateTimeField(null=True, blank=True)
    opted_out_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "address"], name="recipient_address"),
            models.UniqueConstraint(fields=["campaign", "contact"], name="recipient_contact"),
        ]
        indexes = [models.Index(fields=["campaign", "status"], name="recipient_status")]

    def __str__(self):
        return f"{self.address}: {self.status}"


class RateSlot(models.Model):
    """The next free moment to send on a channel, so that bulk sending keeps its pace."""

    channel = models.CharField(max_length=5, choices=Channel, primary_key=True)
    next_at = models.DateTimeField()

    def __str__(self):
        return f"{self.channel} {self.next_at}"
