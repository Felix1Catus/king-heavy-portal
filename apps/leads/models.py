"""Leads: everybody who asked for a machine, from whatever channel (backend.md section 2).

There is no copy of a chat's transcript here. Lead screens read it through `chat_session`, so it
goes when retention deletes the session, and the lead stays.
"""

from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.core import normalize
from apps.core.models import Channel, SiteSettings


def business_today():
    """The date in the office, not in UTC, which is a day ahead on a US evening."""
    return timezone.localdate(timezone=ZoneInfo(SiteSettings.load().business_tz))


class Lead(models.Model):
    class Source(models.TextChoices):
        CHAT = "chat", "Website chat"
        GOOGLE_ADS_FORM = "google_ads_form", "Google Ads form"
        MESSENGER = "messenger", "Messenger"
        PHONE = "phone", "Phone call"
        WEBSITE_FORM = "website_form", "Website form"
        MANUAL = "manual", "Added by hand"

    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        NO_CONNECT = "no_connect", "Could not reach"
        QUOTED = "quoted", "Quoted"
        PENDING = "pending", "Pending"
        INQUIRING = "inquiring", "Inquiring only"
        CONVERTED = "converted", "Converted"
        LOST = "lost", "Lost"

    # Sources that are a conversation, so a lead may still be half filled in.
    CHATS = (Source.CHAT, Source.MESSENGER)

    # A lead moved to one of these has been spoken to.
    REACHED = (
        Status.CONTACTED,
        Status.QUOTED,
        Status.PENDING,
        Status.INQUIRING,
        Status.CONVERTED,
    )
    # Still waiting for us, unless somebody reached them before the status was put back.
    OPEN = (Status.NEW, Status.NO_CONNECT)

    class Fulfilment(models.TextChoices):
        DELIVERY = "delivery", "Delivery"
        PICKUP = "pickup", "Pickup"

    chat_session = models.OneToOneField(
        "chat.ChatSession",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="lead",
    )
    source = models.CharField(max_length=15, choices=Source, default=Source.MANUAL)
    complete = models.BooleanField(default=False)
    wants_person = models.BooleanField("wants a person", default=False)
    status = models.CharField(max_length=10, choices=Status, default=Status.NEW)
    loss_reason = models.CharField("why lost", max_length=200, blank=True)
    contact = models.ForeignKey(
        "contacts.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="leads"
    )
    name = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    email = models.CharField(max_length=254, blank=True)
    equipment = models.ForeignKey(
        "catalog.Equipment",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="machine",
    )
    attachments = models.ManyToManyField("catalog.Attachment", blank=True, related_name="+")
    operator = models.CharField("operator wanted", max_length=20, blank=True)
    fulfilment = models.CharField(
        "delivery or pickup", max_length=8, choices=Fulfilment, blank=True
    )
    zip = models.CharField("job site ZIP", max_length=5, blank=True)
    zip_unknown = models.BooleanField("ZIP outside our list", default=False)
    start_at = models.DateTimeField("start", null=True, blank=True)
    end_at = models.DateTimeField("return", null=True, blank=True)
    job_notes = models.TextField("job notes", blank=True)
    flow_version = models.ForeignKey(
        "flows.FlowVersion",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="+",
    )
    page_url = models.CharField("page", max_length=2000, blank=True)
    tracking = models.JSONField(default=dict, blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    follow_up_at = models.DateTimeField("follow up", null=True, blank=True)
    contract_number = models.CharField(max_length=50, blank=True)
    rental_amount = models.DecimalField(
        "rental amount ($)",
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    converted_at = models.DateTimeField("converted", null=True, blank=True, editable=False)
    converted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField("received", auto_now_add=True)
    completed_at = models.DateTimeField("completed", null=True, blank=True, editable=False)
    first_contacted_at = models.DateTimeField(
        "first contacted", null=True, blank=True, editable=False
    )
    alert_queued_at = models.DateTimeField("team alerted", null=True, blank=True, editable=False)
    # The second alert, for a lead nobody has contacted in time.
    reminded_at = models.DateTimeField("team reminded", null=True, blank=True, editable=False)
    # The sender's own id for the lead (Google Ads' lead_id), so that a repeat adds nothing.
    external_id = models.CharField(
        max_length=200, blank=True, default="", db_default="", editable=False
    )

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(phone="", email=""),
                name="lead_phone_or_email",
                violation_error_message="A lead needs a phone number or an email address.",
            ),
            models.UniqueConstraint(
                fields=["source", "external_id"],
                condition=~Q(external_id=""),
                name="lead_external_id",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "-created_at"], name="lead_status"),
            models.Index(fields=["assigned_to", "status"], name="lead_assigned"),
            models.Index(fields=["phone"], name="lead_phone"),
            models.Index(fields=["email"], name="lead_email"),
            models.Index(fields=["follow_up_at"], name="lead_follow_up"),
        ]

    def __str__(self):
        return self.name or self.phone or self.email or f"Lead {self.pk}"

    def save(self, *args, **kwargs):
        # Kept by the model so that every screen that changes the status records it.
        changed = set()
        if self.status in self.REACHED and self.first_contacted_at is None:
            self.first_contacted_at = timezone.now()
            changed.add("first_contacted_at")
        fields = kwargs.get("update_fields")
        if fields is None or "status" in fields:
            if self.status != self.Status.CONVERTED:
                # Set back after a mistake: it no longer counts as a rental.
                self.converted_at = self.converted_by = None
                changed |= {"converted_at", "converted_by"}
            elif self.converted_at is None:
                self.converted_at = timezone.now()
                changed |= {"converted_at", "converted_by"}
        if fields is not None:
            kwargs["update_fields"] = {*fields, *changed}
        super().save(*args, **kwargs)

    @property
    def unfinished_chat(self):
        """A conversation that stopped half way. A lead typed in by hand with source Messenger
        is none: it has no chat."""
        if self.complete:
            return False
        if self.source == self.Source.MESSENGER:
            return self.chat_session_id is not None
        return self.source == self.Source.CHAT

    @classmethod
    def uncontacted(cls):
        """The filter for the leads nobody has spoken to yet."""
        return Q(first_contacted_at=None, status__in=cls.OPEN)

    @property
    def is_uncontacted(self):
        return self.first_contacted_at is None and self.status in self.OPEN

    def clean(self):
        """Store a typed phone and email as they are matched and texted.

        What is already stored is left alone: a Google Ads lead may hold a phone that cannot be
        read, and staff must still be able to work it.
        """
        errors = {}
        stored = Lead.objects.filter(pk=self.pk).values("phone", "email").first() or {}
        if self.phone and self.phone != stored.get("phone"):
            number = normalize.phone(self.phone)
            if number is None or number.extension:
                errors["phone"] = "Enter a phone number, without an extension."
            else:
                self.phone = number.e164
        if self.email and self.email != stored.get("email"):
            if address := normalize.email(self.email):
                self.email = address
            else:
                errors["email"] = "Enter an email address."
        if errors:
            raise ValidationError(errors)


class LeadNote(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="notes")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    body = models.TextField("note")
    ts = models.DateTimeField("time", auto_now_add=True)

    class Meta:
        verbose_name = "note"
        ordering = ["ts", "pk"]

    def __str__(self):
        return self.body[:50]


class Spend(models.Model):
    """Money paid to bring leads in, typed by hand, so that it can be set against rentals."""

    class Channel(models.TextChoices):
        GOOGLE_ADS = "google_ads", "Google Ads"
        FACEBOOK = "facebook", "Facebook and Messenger"
        WEBSITE = "website", "Website"
        PHONE = "phone", "Phone"
        CAMPAIGNS = "campaigns", "SMS and email campaigns"
        OTHER = "other", "Other"

    channel = models.CharField(max_length=12, choices=Channel)
    amount = models.DecimalField(
        "amount ($)", max_digits=10, decimal_places=2, validators=[MinValueValidator(0)]
    )
    spent_on = models.DateField("date paid", default=business_today)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "spend"
        verbose_name_plural = "spend"
        ordering = ["-spent_on", "-pk"]

    def __str__(self):
        return f"${self.amount} on {self.get_channel_display()}, {self.spent_on}"

    def clean(self):
        if self.spent_on and self.spent_on > business_today():
            raise ValidationError({"spent_on": "Enter money already paid: today or earlier."})


class Alert(models.Model):
    """One text or email to one of our own people, and how it went (backend.md section 8)."""

    class Kind(models.TextChoices):
        NEW_LEAD = "new_lead", "New lead"
        REMINDER = "reminder", "Not contacted yet"
        UPDATE = "update", "Lead changed"
        BUNDLE = "bundle", "Many leads at once"
        TEST = "test", "Test"
        INBOX = "inbox", "Messenger chat waiting"

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting"
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        FAILED = "failed", "Failed"

    lead = models.ForeignKey(
        Lead, null=True, blank=True, on_delete=models.CASCADE, related_name="alerts"
    )
    kind = models.CharField(max_length=8, choices=Kind)
    channel = models.CharField(max_length=5, choices=Channel)
    address = models.CharField("to", max_length=254, blank=True)
    message = models.OneToOneField(
        "messaging.Message", null=True, blank=True, on_delete=models.PROTECT, related_name="alert"
    )
    dedupe_key = models.CharField(max_length=400, unique=True)
    status = models.CharField(max_length=9, choices=Status, default=Status.PENDING)
    reason = models.CharField(max_length=60, blank=True)  # why it failed
    ts = models.DateTimeField("time", auto_now_add=True)

    class Meta:
        verbose_name = "team alert"
        ordering = ["-ts", "-pk"]
        indexes = [
            models.Index(fields=["ts"], condition=Q(status="failed"), name="alert_failed"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} to {self.address or 'nobody'}: {self.status}"

    # Plain words for the reasons a person can do something about.
    REASONS = {
        "main_number_untested": "The main alert number is blank or has not been tested",
        "test_mode": "Test mode is on and this address is not on the test list",
        "opted_out": "This address opted out",
        "bad_address": "The address cannot be read",
        "not_textable": "This number cannot get texts",
        "not_configured": "The live provider is not set up",
        "fake_provider": "No real provider is set up, so nothing was sent",
        "undelivered": "Not delivered",
        "hard_bounce": "The email bounced",
        "timeout": "The provider did not answer",
    }

    @property
    def why(self):
        return self.REASONS.get(self.reason, self.reason)

    @classmethod
    def recent_failures(cls):
        """What the banner counts: the alerts that failed in the last week."""
        since = timezone.now() - timedelta(days=7)
        return cls.objects.filter(status=cls.Status.FAILED, ts__gte=since)
