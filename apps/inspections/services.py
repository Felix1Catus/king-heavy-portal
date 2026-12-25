"""Photos, what is still missing, what needs attention, and the Discord message."""

from io import BytesIO
from zoneinfo import ZoneInfo

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageOps

from apps.core.models import SiteSettings

from .models import Inspection, Photo

Slot = Photo.Slot

# Under Caddy's 12 MB for one request.
MAX_BYTES = 11 * 1024 * 1024
MAX_PIXELS = 50_000_000
MAX_SIDE = 2000
MAX_PHOTOS = 60
# What a phone camera or a screenshot gives. MPO is how Pillow names many phone JPEGs.
FORMATS = {"JPEG", "MPO", "PNG", "WEBP"}

# Slots that hold one photo: a second upload replaces the first.
SINGLE = (
    Slot.STICKER,
    Slot.PLATE,
    Slot.FRONT,
    Slot.BACK,
    Slot.LEFT,
    Slot.RIGHT,
    Slot.FUEL,
    Slot.METER,
    Slot.ATTACHMENT,
)
# Every return needs these.
ALWAYS = (
    Slot.STICKER,
    Slot.PLATE,
    Slot.FRONT,
    Slot.BACK,
    Slot.LEFT,
    Slot.RIGHT,
    Slot.FUEL,
    Slot.METER,
)


def business_zone():
    """The company's time zone: what drivers and the office read times in."""
    return ZoneInfo(SiteSettings.load().business_tz)


class Refused(Exception):
    """The photo was not taken. The message is for the driver."""


def as_jpeg(upload):
    """The upload as an upright JPEG no larger than MAX_SIDE, with no location or camera data."""
    if upload.size > MAX_BYTES:
        raise Refused("That photo is too large. Take it again at a lower resolution.")
    try:
        with Image.open(upload) as image:
            if image.format not in FORMATS:
                raise Refused("That file is not a photo. Use a JPEG or PNG.")
            if image.width * image.height > MAX_PIXELS:
                raise Refused("That photo is too large. Take it again at a lower resolution.")
            image.draft("RGB", (MAX_SIDE, MAX_SIDE))  # a JPEG is then decoded smaller
            upright = ImageOps.exif_transpose(image)
            upright.thumbnail((MAX_SIDE, MAX_SIDE))
            out = BytesIO()
            upright.convert("RGB").save(out, "JPEG", quality=85)
    except Refused:
        raise
    except Exception as error:  # Pillow raises many kinds for a damaged or hostile file
        raise Refused("That photo could not be read. Take it again.") from error
    return out.getvalue()


def _locked_draft(inspection):
    """The inspection's row, locked: nothing is added or removed once it is submitted."""
    row = Inspection.objects.select_for_update().get(pk=inspection.pk)
    if row.submitted:
        raise Refused("This inspection is already submitted and cannot be changed.")
    return row


@transaction.atomic
def add_photo(inspection, slot, upload, attachment_unit=None):
    content = as_jpeg(upload)
    _locked_draft(inspection)
    if slot in SINGLE:
        inspection.photos.filter(slot=slot, attachment_unit=attachment_unit).delete()
    if inspection.photos.count() >= MAX_PHOTOS:
        raise Refused("This inspection has the most photos it can hold. Remove one first.")
    photo = Photo(inspection=inspection, slot=slot, attachment_unit=attachment_unit)
    photo.image.save("photo.jpg", ContentFile(content), save=False)
    photo.save()
    return photo


@transaction.atomic
def remove_photo(inspection, photo_id):
    _locked_draft(inspection)
    inspection.photos.filter(pk=photo_id).delete()


def missing_photos(inspection, *, dirty, damaged):
    """The names of the photos still to be taken."""
    have = {(photo.slot, photo.attachment_unit_id) for photo in inspection.photos.all()}
    slots = {slot for slot, _ in have}
    missing = [Slot(slot).label for slot in ALWAYS if slot not in slots]
    missing += [
        f"Attachment #{unit.number}"
        for unit in inspection.attachments.all()
        if (Slot.ATTACHMENT, unit.pk) not in have
    ]
    if dirty and Slot.DIRT not in slots:
        missing.append("The dirt")
    if damaged and Slot.DAMAGE not in slots:
        missing.append("The damage")
    return missing


def concerns(inspection):
    """What the office should look at first. Every returned machine is held either way."""
    found = []
    if not inspection.unit:
        found.append("The machine is not in the register")
    if inspection.unit_matches == Inspection.Match.NO:
        found.append("Sticker number and serial plate do not match")
    if inspection.attachments_match == Inspection.Match.NO:
        found.append("An attachment does not match the register")
    if inspection.attachments_other:
        found.append(f"Attachments: {inspection.attachments_other}")
    if inspection.condition == Inspection.Condition.DAMAGE:
        found.append("Damage or defect reported")
    if inspection.cleanliness == Inspection.Cleanliness.DIRTY:
        found.append("Returned dirty")
    if (
        inspection.fuel is not None
        and inspection.fuel_at_delivery is not None
        and inspection.fuel < inspection.fuel_at_delivery
    ):
        found.append("Less fuel than at delivery")
    return found


# The equipment channel of each model; a model not named here has none to suggest.
CHANNELS = {"317g": "#317g-skid-steer", "325g": "#325g-skid-steer", "35p": "#mini-excavator"}


def channel(inspection):
    return CHANNELS.get(inspection.unit.equipment.code, "") if inspection.unit else ""


def driver_name(user):
    return user.get_full_name() or user.email.split("@")[0]


def _one_line(text, limit=200):
    """Free text on one line, cut short: a Discord message holds 2,000 characters."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _with_note(label, note):
    return f"{label}: {_one_line(note)}" if note.strip() else label


def discord_message(inspection, zone):
    """The team's "returned / inspection hold" update, filled in. `zone` is the business's."""
    i = inspection
    if i.unit:
        unit = f"#{i.unit.number} / {i.unit.serial}"
    else:
        unit = f"#{_one_line(i.unit_other)} / not in the register"
    attachments = [
        f"#{a.number} / {a.serial or 'serial not recorded'}" for a in i.attachments.all()
    ]
    if i.attachments_other:
        attachments.append(_one_line(i.attachments_other))
    when = timezone.localtime(i.returned_at, zone).strftime("%m/%d/%Y %H:%M %Z")
    match = "yes" if i.unit_matches == Inspection.Match.YES else "NO"
    fuel = i.get_fuel_display()
    if i.fuel_at_delivery is not None:
        fuel += f" (at delivery {i.get_fuel_at_delivery_display()})"
    meter = f"{i.meter_hours} h"
    if i.meter_at_delivery is not None:
        meter += f" (at delivery {i.meter_at_delivery} h)"
    lines = [
        f"Status: RETURNED / INSPECTION HOLD | Unit # / serial: {unit}",
        f"Attachment # / serial: {', '.join(attachments) or 'none'} | Return call #: "
        f"{_one_line(i.return_call)} | Driver: {driver_name(i.driver)}",
        f"Returned: {when} | Location: {_one_line(i.location)} | Sticker match: {match}",
        f"Cleanliness: {_with_note(i.get_cleanliness_display(), i.cleanliness_note)} | "
        f"Condition: {_with_note(i.get_condition_display(), i.damage_note)} | "
        f"Fuel: {fuel} | Meter: {meter}",
        f"Portal daily hours: pending | Photos: return call {_one_line(i.return_call)}, "
        f"portal inspection {i.pk}",
        "Refund review: pending | Next action / owner / ETA: check hours and refund / dispatcher",
    ]
    return "\n".join(lines)
