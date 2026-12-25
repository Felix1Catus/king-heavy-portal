"""Machines, attachments, prices, delivery areas and ZIP codes (backend.md section 2)."""

from django.db import models
from django.db.models import F, Q


class Attachment(models.Model):
    code = models.SlugField(max_length=20, unique=True)  # the chat flow names it by this
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Equipment(models.Model):
    code = models.SlugField(max_length=20, unique=True)  # the chat flow names it by this
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=100, blank=True)
    summary = models.TextField(blank=True)
    units = models.PositiveSmallIntegerField("how many we have", default=0)
    attachments = models.ManyToManyField(
        Attachment, blank=True, related_name="equipment", verbose_name="attachments it takes"
    )
    active = models.BooleanField(default=True)
    sort = models.PositiveSmallIntegerField("order in lists", default=0)

    class Meta:
        verbose_name_plural = "equipment"
        ordering = ["sort", "name"]

    def __str__(self):
        return self.name


class Price(models.Model):
    """One rate for one machine or one attachment. Hidden from the chat unless ticked."""

    class Unit(models.TextChoices):
        DAY = "day", "Day"
        WEEK = "week", "Week"
        MONTH = "month", "Month"
        HOUR = "hour", "Hour"
        FLAT = "flat", "Flat"

    equipment = models.ForeignKey(
        Equipment, null=True, blank=True, on_delete=models.CASCADE, related_name="prices"
    )
    attachment = models.ForeignKey(
        Attachment, null=True, blank=True, on_delete=models.CASCADE, related_name="prices"
    )
    unit = models.CharField("per", max_length=5, choices=Unit)
    amount = models.DecimalField("price in dollars", max_digits=8, decimal_places=2)
    show_in_chat = models.BooleanField("show in the website chat", default=False)

    class Meta:
        ordering = ["equipment", "attachment", "unit"]
        constraints = [
            models.CheckConstraint(
                condition=Q(equipment__isnull=False, attachment__isnull=True)
                | Q(equipment__isnull=True, attachment__isnull=False),
                name="price_one_target",
                violation_error_message="Choose a machine or an attachment, not both.",
            ),
            models.CheckConstraint(
                condition=Q(amount__gte=0),
                name="price_not_negative",
                violation_error_message="A price cannot be below zero.",
            ),
            models.UniqueConstraint(
                fields=["equipment", "attachment", "unit"],
                nulls_distinct=False,
                name="price_unique",
                violation_error_message="There is already a price for this and this period.",
            ),
        ]

    def __str__(self):
        return f"{self.equipment or self.attachment}, per {self.unit}"


class DeliveryZone(models.Model):
    name = models.CharField(max_length=100, unique=True)
    fee_min = models.DecimalField(
        "delivery fee from", max_digits=8, decimal_places=2, null=True, blank=True
    )
    fee_max = models.DecimalField(
        "delivery fee to", max_digits=8, decimal_places=2, null=True, blank=True
    )
    show_in_chat = models.BooleanField("show the fee in the website chat", default=False)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(fee_min__isnull=True)
                | Q(fee_max__isnull=True)
                | Q(fee_min__lte=F("fee_max")),
                name="deliveryzone_fee_order",
                violation_error_message="The lower fee cannot be above the higher one.",
            ),
        ]

    def __str__(self):
        return self.name


class ZipCode(models.Model):
    """Florida and Georgia ZIP codes, loaded by `manage.py load_zips`."""

    zip = models.CharField("ZIP", max_length=5, primary_key=True)
    state = models.CharField(max_length=2)
    city = models.CharField(max_length=180)
    zone = models.ForeignKey(
        DeliveryZone,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="zips",
        verbose_name="delivery zone",
    )

    class Meta:
        verbose_name = "ZIP code"
        ordering = ["zip"]

    def __str__(self):
        return self.zip
