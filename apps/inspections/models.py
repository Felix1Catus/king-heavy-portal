"""Return inspections, and the equipment register they are checked against.

A driver records what they saw when a rental comes back. No money is worked out here: the
dispatcher calculates the refund from this evidence and a manager approves it. Serial numbers are
business data, so none is in the repository; an Admin types them or runs `manage.py load_register`.
"""

from uuid import uuid4

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.db.models.signals import post_delete
from django.dispatch import receiver


def serial_of(typed):
    """A serial as it is stored: capitals, no spaces."""
    return "".join((typed or "").split()).upper()


def driver_name(user):
    return user.get_full_name() or user.email.split("@")[0]


class Unit(models.Model):
    """One machine of the fleet, by the number on its sticker."""

    number = models.PositiveSmallIntegerField(
        "sticker number", unique=True, validators=[MinValueValidator(1)]
    )
    serial = models.CharField("serial number", max_length=40, unique=True)
    equipment = models.ForeignKey(
        "catalog.Equipment",
        on_delete=models.PROTECT,
        related_name="fleet",
        verbose_name="model",
    )
    active = models.BooleanField("in the fleet", default=True)

    class Meta:
        ordering = ["number"]
        verbose_name = "machine"
        verbose_name_plural = "machine register"

    def __str__(self):
        return f"#{self.number} {self.equipment.name}, serial {self.serial}"

    def save(self, *args, **kwargs):
        self.serial = serial_of(self.serial)
        super().save(*args, **kwargs)

    def clean(self):
        self.serial = serial_of(self.serial)


class AttachmentUnit(models.Model):
    """One bucket, hammer, grapple or set of forks, by the number on its sticker."""

    number = models.PositiveSmallIntegerField(
        "sticker number", unique=True, validators=[MinValueValidator(1)]
    )
    serial = models.CharField("serial number", max_length=60, blank=True)
    attachment = models.ForeignKey(
        "catalog.Attachment",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="fleet",
        verbose_name="type",
    )
    active = models.BooleanField("in the fleet", default=True)

    class Meta:
        ordering = ["number"]
        verbose_name = "attachment"
        verbose_name_plural = "attachment register"
        constraints = [
            models.UniqueConstraint(
                fields=["serial"],
                condition=~Q(serial=""),
                name="attachmentunit_serial_unique",
                violation_error_message="Another attachment has this serial number.",
            ),
        ]

    def __str__(self):
        kind = f" {self.attachment.name}" if self.attachment else ""
        return f"#{self.number}{kind}, serial {self.serial or 'not recorded'}"

    def save(self, *args, **kwargs):
        self.serial = serial_of(self.serial)
        super().save(*args, **kwargs)

    def clean(self):
        self.serial = serial_of(self.serial)


class Inspection(models.Model):
    """One machine coming back. A draft until the driver submits it; evidence after that."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Not submitted"
        SUBMITTED = "submitted", "Submitted"

    class Match(models.TextChoices):
        YES = "yes", "Yes, they match"
        NO = "no", "No, they do not match"

    class Cleanliness(models.TextChoices):
        CLEAN = "clean", "Clean"
        DIRTY = "dirty", "Dirty"

    class Condition(models.TextChoices):
        OK = "ok", "No new damage"
        DAMAGE = "damage", "Damage or defect"

    FUEL = [
        (0, "Empty"),
        (1, "1/8"),
        (2, "1/4"),
        (3, "3/8"),
        (4, "1/2"),
        (5, "5/8"),
        (6, "3/4"),
        (7, "7/8"),
        (8, "Full"),
    ]

    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    driver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField("started", auto_now_add=True)
    submitted_at = models.DateTimeField("submitted", null=True, blank=True)

    return_call = models.CharField("return call number", max_length=30)
    contract = models.CharField("contract number", max_length=30, blank=True)
    unit = models.ForeignKey(
        Unit, null=True, blank=True, on_delete=models.PROTECT, related_name="inspections"
    )
    unit_other = models.CharField(
        "sticker number, if it is not in the list", max_length=20, blank=True
    )
    attachments = models.ManyToManyField(AttachmentUnit, blank=True, related_name="inspections")
    attachments_other = models.CharField("attachments not in the list", max_length=200, blank=True)
    attachments_missing = models.CharField(
        "attachments that are missing", max_length=200, blank=True
    )

    serial_seen = models.CharField("serial number on the plate", max_length=60, blank=True)
    unit_matches = models.CharField(
        "do the sticker number and serial plate match?", max_length=3, choices=Match, blank=True
    )
    attachments_match = models.CharField(
        "do the attachments match?", max_length=3, choices=Match, blank=True
    )
    fuel = models.PositiveSmallIntegerField("fuel level now", choices=FUEL, null=True, blank=True)
    fuel_at_delivery = models.PositiveSmallIntegerField(
        "fuel level at delivery", choices=FUEL, null=True, blank=True
    )
    meter_hours = models.DecimalField(
        "hour meter now",
        max_digits=8,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    meter_at_delivery = models.DecimalField(
        "hour meter at delivery",
        max_digits=8,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    cleanliness = models.CharField(max_length=5, choices=Cleanliness, blank=True)
    cleanliness_note = models.CharField("what is dirty", max_length=300, blank=True)
    condition = models.CharField(max_length=6, choices=Condition, blank=True)
    damage_note = models.TextField("what is damaged", max_length=1000, blank=True)
    returned_at = models.DateTimeField("returned at", null=True, blank=True)
    location = models.CharField("where it was returned", max_length=200, blank=True)
    notes = models.TextField("anything else", max_length=1000, blank=True)
    # What the register and the account said at the moment of submitting: see `facts`.
    record = models.JSONField(default=dict, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "return inspection"

    def __str__(self):
        return f"Return call {self.return_call}, {self.unit_label}"

    @property
    def submitted(self):
        return self.status == self.Status.SUBMITTED

    def _unit_facts(self):
        unit = self.unit
        if unit is None:
            return None
        return {
            "number": unit.number,
            "serial": unit.serial,
            "model": unit.equipment.name,
            "code": unit.equipment.code,
        }

    def snapshot(self):
        """The driver, machine and attachments as the accounts and the register name them now."""
        return {
            "driver": driver_name(self.driver),
            "unit": self._unit_facts(),
            "attachments": [
                {
                    "id": unit.pk,
                    "number": unit.number,
                    "serial": unit.serial,
                    "kind": unit.attachment.name if unit.attachment else "",
                }
                for unit in self.attachments.select_related("attachment").order_by("number")
            ],
        }

    @property
    def facts(self):
        """For a submitted inspection, what was true then: a later edit to the register or to an
        account must not rewrite the record."""
        return self.record or self.snapshot()

    @property
    def unit_label(self):
        unit = self.record["unit"] if self.record else self._unit_facts()
        if unit:
            return f"#{unit['number']} {unit['model']}"
        return f"#{self.unit_other} (not in the register)"


def photo_path(photo, filename):
    """A random name: the uploader's is never used."""
    return f"inspections/{photo.inspection_id}/{uuid4().hex}.jpg"


def thumbnail_path(photo, filename):
    return f"inspections/{photo.inspection_id}/small-{uuid4().hex}.jpg"


class Photo(models.Model):
    class Slot(models.TextChoices):
        STICKER = "sticker", "Sticker number"
        PLATE = "plate", "Serial plate"
        FRONT = "front", "Front"
        BACK = "back", "Back"
        LEFT = "left", "Left side"
        RIGHT = "right", "Right side"
        FUEL = "fuel", "Fuel gauge"
        METER = "meter", "Hour meter"
        ATTACHMENT = "attachment", "Attachment sticker and serial"
        DIRT = "dirt", "Dirt"
        DAMAGE = "damage", "Damage"

    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="photos")
    slot = models.CharField(max_length=10, choices=Slot)
    attachment_unit = models.ForeignKey(
        AttachmentUnit, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    image = models.FileField(upload_to=photo_path)
    thumbnail = models.FileField(upload_to=thumbnail_path)
    uploaded_at = models.DateTimeField("uploaded", auto_now_add=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return self.get_slot_display()


@receiver(post_delete, sender=Photo)
def _delete_files(sender, instance, **kwargs):
    """The files go with their row, also when a whole inspection is deleted, once that commits."""
    for file in (instance.image, instance.thumbnail):
        transaction.on_commit(lambda file=file: file.delete(save=False))
