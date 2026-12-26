"""Contacts, their phones and emails, and groups (backend.md section 2).

Phones and emails, and Do not contact, are written through contacts/services.py.
"""

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from taggit.managers import TaggableManager

from apps.core import normalize
from apps.core.models import Channel


class Contact(models.Model):
    class Source(models.TextChoices):
        TOWBOOK = "towbook", "Towbook"
        UPLOAD = "upload", "Spreadsheet upload"
        CHAT = "chat", "Website chat"
        WEBSITE_FORM = "website_form", "Website form"
        SIGNUP_PAGE = "signup_page", "Sign-up page"
        MANUAL = "manual", "Added by hand"

    first_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100, blank=True)
    company = models.CharField(max_length=150, blank=True)
    notes = models.TextField(blank=True)
    source = models.CharField(max_length=12, choices=Source, default=Source.MANUAL)
    # The import that added the contact, if one did.
    source_batch = models.ForeignKey(
        "imports.ImportBatch",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    # Set by contacts/services.py only. Every address of such a contact is opted out.
    do_not_contact_at = models.DateTimeField(
        "do not contact since", null=True, blank=True, editable=False
    )
    do_not_contact_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    # Set by contacts/services.merge. A merged contact is hidden, and never deleted by the merge.
    merged_into = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="merged_from",
    )
    tags = TaggableManager(blank=True)
    created_at = models.DateTimeField("added", auto_now_add=True)
    updated_at = models.DateTimeField("changed", auto_now=True)

    class Meta:
        ordering = ["last_name", "first_name", "pk"]
        indexes = [
            models.Index(fields=["last_name", "first_name"], name="contact_name"),
            models.Index(fields=["-created_at"], name="contact_newest"),
            GinIndex(
                fields=["first_name", "last_name", "company"],
                opclasses=["gin_trgm_ops"] * 3,
                name="contact_name_trgm",
            ),
        ]

    def __str__(self):
        name = f"{self.first_name} {self.last_name}".strip()
        return name or self.company or f"Contact {self.pk}"


class ContactMethod(models.Model):
    """One phone number or email address. Each belongs to one contact only."""

    class Kind(models.TextChoices):
        PHONE = "phone", "Phone"
        EMAIL = "email", "Email"

    class Status(models.TextChoices):
        OK = "ok", "OK"
        BOUNCED = "bounced", "Bounced"
        INVALID = "invalid", "Invalid"

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="methods")
    kind = models.CharField(max_length=5, choices=Kind)
    value = models.CharField("number or address", max_length=254)
    raw = models.CharField("as typed", max_length=254, blank=True)
    status = models.CharField(max_length=8, choices=Status, default=Status.OK)
    is_primary = models.BooleanField("primary", default=False)
    created_at = models.DateTimeField("added", auto_now_add=True)

    class Meta:
        verbose_name = "phone or email"
        verbose_name_plural = "phones and emails"
        ordering = ["kind", "-is_primary", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "value"],
                name="contactmethod_unique",
                violation_error_message="A contact already has this number or address.",
            ),
            models.UniqueConstraint(
                fields=["contact", "kind"],
                condition=Q(is_primary=True),
                name="contactmethod_one_primary",
            ),
        ]

    def __str__(self):
        return self.value

    @property
    def channel(self):
        return Channel.SMS if self.kind == self.Kind.PHONE else Channel.EMAIL

    def clean(self):
        """Store the value normalised, keeping what was typed (and any extension) in `raw`."""
        typed = self.value
        if self.kind == self.Kind.PHONE:
            number = normalize.phone(typed)
            if number is None:
                raise ValidationError({"value": "Enter a phone number."})
            self.value = number.e164
            kept = normalize.phone(self.raw)
            unchanged = kept is not None and kept.e164 == self.value
        elif self.kind == self.Kind.EMAIL:
            address = normalize.email(typed)
            if address is None:
                raise ValidationError({"value": "Enter an email address."})
            self.value = address
            unchanged = normalize.email(self.raw) == self.value
        else:
            return
        if not unchanged:
            self.raw = typed[:254]


class Group(models.Model):
    """Named people, a saved filter, or both. contacts/filters.py says who is in it."""

    name = models.CharField(max_length=100, unique=True)
    members = models.ManyToManyField(Contact, blank=True, related_name="groups")
    filter_params = models.JSONField("saved filter", default=dict, blank=True)

    class Meta:
        verbose_name = "contact group"
        ordering = ["name"]

    def __str__(self):
        return self.name
