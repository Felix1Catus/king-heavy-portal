"""Settings, provider keys, activity log, heartbeats, counters and the test list (backend.md 2)."""

from datetime import time
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import F, Q

from . import normalize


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
    # Kept for paperwork only: nothing reads it, shows it to the public or sends it (D-241).
    ein = models.CharField(
        "EIN",
        max_length=10,
        blank=True,
        db_default="",
        default="",
        validators=[
            RegexValidator(
                r"^[0-9]{2}-[0-9]{7}\Z", "Enter the EIN as NN-NNNNNNN, for example 00-0000000."
            )
        ],
    )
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
    follow_up_reminder_minutes = models.PositiveSmallIntegerField(
        "minutes before an uncontacted lead alerts again",
        default=30,
        db_default=30,
        help_text="Sent once, during business hours. 0 switches it off.",
    )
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
    # Public: the chat page carries it. Empty: the server's TURNSTILE_SITE_KEY, if any.
    turnstile_site_key = models.CharField(
        "Turnstile site key", max_length=100, blank=True, db_default="", default=""
    )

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

    def save(self, *args, **kwargs):
        # A test text proves one number: a new one has not been tried.
        if self.alert_main_number_tested_at and (
            SiteSettings.objects.filter(pk=self.pk)
            .exclude(alert_main_number=self.alert_main_number)
            .exists()
        ):
            self.alert_main_number_tested_at = None
            if (fields := kwargs.get("update_fields")) is not None:
                kwargs["update_fields"] = {*fields, "alert_main_number_tested_at"}
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]

    def clean(self):
        """Normalise numbers and addresses. The main number must be one that can get texts."""
        errors = {}
        for name in ("office_phone", "sms_from_alerts", "sms_from_marketing", "alert_main_number"):
            typed = getattr(self, name)
            if not typed:
                continue
            number = normalize.phone(typed)
            if number is None or number.extension:
                errors[name] = "Enter a phone number, without an extension."
            else:
                setattr(self, name, number.e164)
        if self.sms_from_marketing and self.sms_from_marketing == self.sms_from_alerts:
            errors["sms_from_marketing"] = "Offers need a number of their own, not the alerts one."
        for name in ("twilio_service_alerts", "twilio_service_marketing"):
            setattr(self, name, getattr(self, name).strip())
            if getattr(self, name) and not getattr(self, name).startswith("MG"):
                errors[name] = "A messaging service SID starts with MG."
        service = self.twilio_service_marketing
        if service and service == self.twilio_service_alerts:
            errors["twilio_service_marketing"] = (
                "Offers need a messaging service of their own, not the alerts one."
            )
        self.email_reply_domain = self.email_reply_domain.strip().lstrip("@").casefold()
        if self.email_reply_domain and not normalize.DOMAIN.fullmatch(self.email_reply_domain):
            errors["email_reply_domain"] = "Enter only the domain, for example reply.example.com."
        for entry in self.frame_ancestors or []:
            entry = entry.strip().rstrip("/")
            host = entry.partition("://")[2] or entry
            # A lone word is a slip, not a website; localhost is for trying it out.
            if not normalize.SITE.fullmatch(entry) or not (
                "." in host or host.partition(":")[0] == "localhost"
            ):
                errors["frame_ancestors"] = (
                    f'"{entry}" is not a website address. Use addresses like '
                    "https://www.example.com with no page after it, separated by commas."
                )
                break
        main = self.alert_main_number
        if main and "alert_main_number" not in errors:
            if not normalize.textable(main):
                errors["alert_main_number"] = "Enter a US number that can get texts."
            elif (self.test_mode or settings.FORCE_TEST_MODE) and not (
                TestAddress.objects.filter(channel=Channel.SMS, address=main).exists()
            ):
                errors["alert_main_number"] = (
                    "While test mode is on, this number must be on the test list."
                )
        for name in ("email_from_alerts", "email_from_marketing"):
            if typed := getattr(self, name):
                if address := normalize.email(typed):
                    setattr(self, name, address)
                else:
                    errors[name] = "Not an email address."
        extra = [normalize.email(typed) for typed in self.alert_extra_emails or []]
        if None in extra:
            errors["alert_extra_emails"] = "One of these is not an email address."
        else:
            self.alert_extra_emails = list(dict.fromkeys(extra))
        try:
            ZoneInfo(self.business_tz)
        except (KeyError, ValueError):
            errors["business_tz"] = "Not a time zone name, such as America/New_York."
        if errors:
            raise ValidationError(errors)


class Secret(models.Model):
    """A provider's key, encrypted. apps/core/secrets.py encrypts and reads it.

    Never register this model with auditlog.
    """

    class Name(models.TextChoices):
        TWILIO_ACCOUNT_SID = "twilio_account_sid", "Twilio account SID"
        TWILIO_API_KEY_SID = "twilio_api_key_sid", "Twilio API key SID"
        TWILIO_API_KEY_SECRET = "twilio_api_key_secret", "Twilio API key secret"
        TWILIO_AUTH_TOKEN = "twilio_auth_token", "Twilio auth token"
        POSTMARK_SERVER_TOKEN = "postmark_server_token", "Postmark server token"
        TURNSTILE_SECRET = "turnstile_secret", "Turnstile secret key"
        GOOGLE_ADS_KEY = "google_ads_key", "Google Ads lead form key"
        INTAKE_HMAC = "intake_hmac", "Website form signing key"
        INTAKE_HMAC_PREVIOUS = "intake_hmac_previous", "Website form signing key, previous"
        META_APP_SECRET = "meta_app_secret", "Meta app secret"
        META_PAGE_TOKEN = "meta_page_token", "Facebook Page access token"
        META_VERIFY_TOKEN = "meta_verify_token", "Meta webhook verify token"

    name = models.CharField(max_length=50, unique=True, choices=Name)
    ciphertext = models.BinaryField()
    updated_at = models.DateTimeField("saved at", auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="saved by",
    )

    class Meta:
        verbose_name = "provider key"
        verbose_name_plural = "provider keys"
        ordering = ["name"]

    def __str__(self):
        return self.name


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

    @classmethod
    def has(cls, channel, address):
        """Is this address, already normalised, on the list? (backend.md section 3)"""
        return cls.objects.filter(channel=channel, address=address).exists()

    def clean(self):
        """Store the address as the send gate will compare it."""
        if self.channel == Channel.SMS:
            number = normalize.phone(self.address)
            if number is None or number.extension or not normalize.textable(number.e164):
                raise ValidationError({"address": "Enter a US number that can get texts."})
            self.address = number.e164
        elif self.channel == Channel.EMAIL:
            address = normalize.email(self.address)
            if address is None:
                raise ValidationError({"address": "Enter an email address."})
            self.address = address
