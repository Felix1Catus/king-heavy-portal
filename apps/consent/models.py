"""Consent wording, history, current state and opt-outs (backend.md sections 2 and 5).

Only consent/services.py writes events, states and suppressions. The database itself refuses to
change history, a published wording, or to delete an opt-out (migration 0002).
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Max, Q
from django.utils import timezone

from apps.core import normalize
from apps.core.models import Channel


class Purpose(models.TextChoices):
    QUOTE = "quote", "Quote"
    MARKETING = "marketing", "Offers"


class Immutable(Exception):
    """This row is part of the record and stays as it is."""


class ConsentText(models.Model):
    """The words beside a tick box. A published version never changes."""

    class Key(models.TextChoices):
        SMS_QUOTE = "sms_quote", "Texts about a quote"
        SMS_MARKETING = "sms_marketing", "Offers by text"
        EMAIL_MARKETING = "email_marketing", "Offers by email"

    COVERS = {
        Key.SMS_QUOTE: (Channel.SMS, Purpose.QUOTE),
        Key.SMS_MARKETING: (Channel.SMS, Purpose.MARKETING),
        Key.EMAIL_MARKETING: (Channel.EMAIL, Purpose.MARKETING),
    }

    key = models.CharField("box", max_length=20, choices=Key)
    version = models.PositiveIntegerField(editable=False)
    body = models.TextField("wording")
    published_at = models.DateTimeField("published", null=True, blank=True, editable=False)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        verbose_name = "consent wording"
        verbose_name_plural = "consent wording"
        ordering = ["key", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["key", "version"], name="consenttext_version")
        ]

    def __str__(self):
        return f"{self.get_key_display()}, version {self.version}"

    def save(self, *args, **kwargs):
        self._refuse_if_published()
        if self.version is None:
            latest = ConsentText.objects.filter(key=self.key).aggregate(Max("version"))
            self.version = (latest["version__max"] or 0) + 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        self._refuse_if_published()
        return super().delete(*args, **kwargs)

    def _refuse_if_published(self):
        if self.pk and ConsentText.objects.filter(pk=self.pk, published_at__isnull=False).exists():
            raise Immutable("Published wording does not change. Add a new version.")


class ConsentEvent(models.Model):
    """What happened, in order. Rows are added and never changed."""

    class Action(models.TextChoices):
        REQUESTED = "requested", "Box shown"
        CONFIRM_SENT = "confirm_sent", "Confirmation sent"
        CONFIRMED = "confirmed", "Confirmed"
        WITHDRAWN = "withdrawn", "Opted out"
        LIFTED = "lifted", "Opt-out lifted"

    class Source(models.TextChoices):
        CHAT = "chat", "Website chat"
        WEBSITE_FORM = "website_form", "Website form"
        SIGNUP_PAGE = "signup_page", "Sign-up page"
        SMS_REPLY = "sms_reply", "Text reply"
        EMAIL_LINK = "email_link", "Email"
        STAFF = "staff", "Staff"
        PAPER = "paper", "Paper"

    channel = models.CharField(max_length=5, choices=Channel)
    address = models.CharField(max_length=254)
    purpose = models.CharField(max_length=9, choices=Purpose)
    action = models.CharField(max_length=12, choices=Action)
    source = models.CharField(max_length=12, choices=Source)
    text = models.ForeignKey(
        ConsentText, null=True, blank=True, on_delete=models.PROTECT, verbose_name="wording"
    )
    box_checked = models.BooleanField("box ticked", null=True, blank=True)
    # No database constraint: deleting a contact or a user leaves the history as it was written.
    contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    # Plain numbers: the chat and inbound tables come with later tasks.
    chat_session_id = models.BigIntegerField(null=True, blank=True)
    inbound_id = models.BigIntegerField(null=True, blank=True)
    ip = models.GenericIPAddressField("IP address", null=True, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    page_url = models.CharField("page", max_length=2000, blank=True)
    evidence = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField("time", default=timezone.now)

    class Meta:
        verbose_name = "consent event"
        ordering = ["-occurred_at", "-pk"]
        indexes = [
            models.Index(
                fields=["channel", "address", "purpose", "-occurred_at"],
                name="consentevent_address",
            )
        ]

    def __str__(self):
        return f"{self.get_action_display()}: {self.channel} {self.address}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise Immutable("Consent history is only added to.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise Immutable("Consent history is only added to.")


class ConsentState(models.Model):
    """Where one address stands for one purpose. The events say how it got there."""

    class Status(models.TextChoices):
        NONE = "none", "No consent"
        PENDING = "pending", "Awaiting confirmation"
        CONFIRMED = "confirmed", "Consented"
        WITHDRAWN = "withdrawn", "Opted out"

    channel = models.CharField(max_length=5, choices=Channel)
    address = models.CharField(max_length=254)
    purpose = models.CharField(max_length=9, choices=Purpose)
    status = models.CharField(max_length=9, choices=Status, default=Status.NONE)
    pending_expires_at = models.DateTimeField(null=True, blank=True)
    confirm_sent_at = models.DateTimeField(null=True, blank=True)
    last_event = models.ForeignKey(
        ConsentEvent,
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "address", "purpose"], name="consentstate_unique"
            )
        ]
        indexes = [
            models.Index(fields=["channel", "purpose", "status"], name="consentstate_status")
        ]

    def __str__(self):
        return f"{self.channel} {self.address} {self.purpose}: {self.status}"


class SuppressionQuerySet(models.QuerySet):
    def active(self, channel=None, address=None):
        rows = self.filter(lifted_at__isnull=True)
        return rows if channel is None else rows.filter(channel=channel, address=address)


class Suppression(models.Model):
    """An opt-out, kept against the address itself: it outlives any contact."""

    class Scope(models.TextChoices):
        ALL = "all", "Everything"
        MARKETING = "marketing", "Offers only"

    class Reason(models.TextChoices):
        SMS_STOP = "sms_stop", "Texted STOP"
        SMS_21610 = "sms_21610", "Carrier says STOP"
        EMAIL_UNSUBSCRIBE = "email_unsubscribe", "Unsubscribed"
        HARD_BOUNCE = "hard_bounce", "Address bounced"
        COMPLAINT = "complaint", "Marked as spam"
        DO_NOT_CONTACT = "do_not_contact", "Do not contact"
        MANUAL = "manual", "Entered by staff"

    channel = models.CharField(max_length=5, choices=Channel)
    address = models.CharField("number or address", max_length=254)
    scope = models.CharField("stops", max_length=9, choices=Scope, default=Scope.ALL)
    reason = models.CharField(max_length=20, choices=Reason, default=Reason.MANUAL)
    detail = models.CharField("note", max_length=500, blank=True)
    created_at = models.DateTimeField("added", auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    lifted_at = models.DateTimeField("lifted", null=True, blank=True, editable=False)
    lifted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    lift_reason = models.CharField("why lifted", max_length=500, blank=True, editable=False)

    objects = SuppressionQuerySet.as_manager()

    class Meta:
        verbose_name = "opt-out"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "address", "reason"],
                condition=Q(lifted_at__isnull=True),
                name="suppression_one_active",
                violation_error_message="This address is already opted out for this reason.",
            )
        ]
        indexes = [
            models.Index(
                fields=["channel", "address"],
                condition=Q(lifted_at__isnull=True),
                name="suppression_active",
            )
        ]

    def __str__(self):
        return f"{self.channel} {self.address}: {self.get_reason_display()}"

    def clean(self):
        """A typed address is stored as the send gate will compare it."""
        if self.channel == Channel.SMS:
            number = normalize.phone(self.address)
            if number is None:
                raise ValidationError({"address": "Enter a phone number."})
            self.address = number.e164
        elif self.channel == Channel.EMAIL:
            address = normalize.email(self.address)
            if address is None:
                raise ValidationError({"address": "Enter an email address."})
            self.address = address

    def delete(self, *args, **kwargs):
        raise Immutable("An opt-out is lifted, never deleted.")
