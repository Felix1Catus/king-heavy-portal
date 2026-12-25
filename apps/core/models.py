"""Settings, activity log, heartbeats, rate counters and the test list (backend.md section 2)."""

from datetime import time
from decimal import Decimal

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q


class Channel(models.TextChoices):
    SMS = "sms", "Text"
    EMAIL = "email", "Email"


def _text(label="", **kwargs):
    return models.CharField(label, max_length=200, blank=True, **kwargs)


def _phone(label, **kwargs):
    return models.CharField(label, max_length=32, blank=True, **kwargs)


def _count(label, default, minimum=0):
    return models.PositiveSmallIntegerField(
        label, default=default, validators=[MinValueValidator(minimum)]
    )


class SiteSettings(models.Model):
    """The single row of settings. The database refuses looser marketing hours or caps."""

    legal_name = _text("legal company name")
    postal_address = models.TextField(blank=True)
    office_phone = _phone("office phone")
    business_tz = models.CharField("business time zone", max_length=64, default="America/New_York")
    business_open = models.TimeField("opens", default=time(7))
    business_close = models.TimeField("closes", default=time(2), help_text="May be past midnight.")
    marketing_start = models.TimeField("marketing from", default=time(9))
    marketing_end = models.TimeField("marketing until", default=time(20))
    marketing_cap_24h = _count("marketing texts per number per day", 3)
    marketing_cap_30d = _count("marketing texts per number per month", 4)

    alert_main_number = _phone("main number for alerts")
    alert_main_number_tested_at = models.DateTimeField(
        "main number tested at", null=True, blank=True
    )
    alert_extra_emails = ArrayField(
        models.EmailField(), default=list, blank=True, verbose_name="extra alert emails"
    )
    sms_from_alerts = _phone("alerts text number")
    sms_from_marketing = _phone("marketing text number")
    twilio_service_alerts = _text("Twilio messaging service, alerts")
    twilio_service_marketing = _text("Twilio messaging service, marketing")
    marketing_sms_enabled = models.BooleanField("marketing texts switched on", default=False)
    email_from_alerts = models.EmailField("alerts sender email", blank=True)
    email_from_marketing = models.EmailField("marketing sender email", blank=True)
    email_reply_domain = _text("reply domain")

    sms_per_second = _count("texts per second", 1, minimum=1)
    email_per_second = _count("emails per second", 10, minimum=1)
    sms_segment_cost = models.DecimalField(
        "cost per text segment", max_digits=6, decimal_places=4, default=Decimal("0.0128")
    )
    partial_lead_minutes = _count("minutes before an unfinished chat alerts", 10, minimum=1)
    alert_bundle_over_per_hour = _count("bundle alerts over this many an hour", 20, minimum=1)
    visitor_per_address_day = _count("visitor messages per address per day", 2)
    visitor_per_hour = _count("visitor messages per hour", 30)

    test_mode = models.BooleanField(default=True)
    sending_paused = models.BooleanField(default=False)
    paused_reason = _text("why sending is paused")

    chat_retention_months = _count("months to keep chats", 24, minimum=1)
    consent_retention_years = _count("years to keep consent records", 5, minimum=1)
    frame_ancestors = ArrayField(
        models.CharField(max_length=200),
        default=list,
        blank=True,
        verbose_name="sites that may show the chat",
    )
    privacy_url = models.URLField("privacy policy address", blank=True)
    terms_url = models.URLField("texting terms address", blank=True)

    class Meta:
        verbose_name = "settings"
        verbose_name_plural = "settings"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="sitesettings_single_row"),
            models.CheckConstraint(
                condition=Q(
                    marketing_start__gte=time(9),
                    marketing_end__lte=time(20),
                    marketing_start__lt=F("marketing_end"),
                ),
                name="sitesettings_marketing_hours",
                violation_error_message="Marketing hours must be within 09:00 to 20:00, "
                "and start before they end.",
            ),
            models.CheckConstraint(
                condition=Q(marketing_cap_24h__lte=3, marketing_cap_30d__lte=4),
                name="sitesettings_marketing_caps",
                violation_error_message="Marketing caps may be at most 3 a day and 4 a month.",
            ),
            models.CheckConstraint(
                condition=Q(alert_main_number="")
                | ~(
                    Q(alert_main_number=F("sms_from_alerts"))
                    | Q(alert_main_number=F("sms_from_marketing"))
                ),
                name="sitesettings_main_number_not_a_sender",
                violation_error_message="The main number cannot be one of the sending numbers.",
            ),
        ]

    def __str__(self):
        return "Settings"

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class ActivityEvent(models.Model):
    """Who did what: logins, imports, sends, publishes and settings changes."""

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    verb = models.CharField(max_length=50)
    object_type = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    data = models.JSONField(default=dict, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    ts = models.DateTimeField("time", auto_now_add=True)

    class Meta:
        verbose_name = "activity"
        verbose_name_plural = "activity log"
        ordering = ["-ts", "-pk"]
        indexes = [
            models.Index(fields=["verb", "-ts"], name="activity_verb_ts"),
            models.Index(fields=["object_type", "object_id"], name="activity_object"),
        ]

    def __str__(self):
        return f"{self.verb} at {self.ts:%Y-%m-%d %H:%M} UTC"


class Heartbeat(models.Model):
    name = models.CharField(max_length=50, primary_key=True)
    at = models.DateTimeField()

    def __str__(self):
        return self.name


class RateCounter(models.Model):
    """The only counter. Bump it with INSERT .. ON CONFLICT DO UPDATE .. RETURNING n."""

    key = models.CharField(max_length=200)
    window_start = models.DateTimeField()
    n = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["key", "window_start"], name="ratecounter_window")
        ]

    def __str__(self):
        return self.key


class TestAddress(models.Model):
    """The test list: in test mode, nothing is sent to any other address."""

    __test__ = False  # not a test class, whatever pytest makes of the name

    channel = models.CharField(max_length=5, choices=Channel)
    address = models.CharField(max_length=254)
    label = models.CharField("whose it is", max_length=100, blank=True)

    class Meta:
        verbose_name = "test list entry"
        verbose_name_plural = "test list"
        ordering = ["channel", "address"]
        constraints = [
            models.UniqueConstraint(fields=["channel", "address"], name="testaddress_unique")
        ]

    def __str__(self):
        return f"{self.channel} {self.address}"
