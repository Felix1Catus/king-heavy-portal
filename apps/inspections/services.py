"""Photos, what is still missing, what needs attention, and the Discord message."""

from io import BytesIO
from threading import BoundedSemaphore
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
# A phone camera gives up to 50 MP, as a JPEG. A PNG is a screenshot, and is decoded in full: a
# tiny file of a huge picture would take hundreds of megabytes of the server's 2 GB.
MAX_PIXELS = {"JPEG": 50_000_000, "MPO": 50_000_000, "PNG": 16_000_000}
MAX_SIDE = 2000
SMALL_SIDE = 400
MAX_PHOTOS = 60
# One picture at a time in each web process: they are what takes memory here.
_CONVERTING = BoundedSemaphore(1)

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
)
# Every return needs these.
ALWAYS = SINGLE


def business_zone():
    """The company's time zone: what drivers and the office read times in."""
    return ZoneInfo(SiteSettings.load().business_tz)


class Refused(Exception):
    """The photo was not taken. The message is for the driver."""


TOO_LARGE = "That photo is too large. Take it again at a lower resolution."
UNREADABLE = "That file could not be read as a photo. Take it again, as a JPEG or PNG."


def _jpeg(image):
    out = BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


def as_jpeg(upload):
    """The upload as an upright JPEG no larger than MAX_SIDE, with no location or camera data,
    and a small copy of it for the page."""
    if upload.size > MAX_BYTES:
        raise Refused(TOO_LARGE)
    try:
        # MPO, which many phones write, is opened by the JPEG reader.
        with _CONVERTING, Image.open(upload, formats=["JPEG", "PNG"]) as image:
            if image.width * image.height > MAX_PIXELS.get(image.format, 0):
                raise Refused(TOO_LARGE)
            # A JPEG can be decoded at a half, a quarter or an eighth, which takes far less memory.
            if (longest := max(image.size)) > MAX_SIDE:
                wanted = (image.width * MAX_SIDE // longest, image.height * MAX_SIDE // longest)
                image.draft("RGB", wanted)
            image.thumbnail((MAX_SIDE, MAX_SIDE))  # before turning: less to hold
            upright = ImageOps.exif_transpose(image).convert("RGB")
            full = _jpeg(upright)
            upright.thumbnail((SMALL_SIDE, SMALL_SIDE))
            return full, _jpeg(upright)
    except Refused:
        raise
    except Exception as error:  # Pillow raises many kinds for a damaged or hostile file
        raise Refused(UNREADABLE) from error


def _locked_draft(inspection):
    """The inspection's row, locked: nothing is added or removed once it is submitted."""
    row = Inspection.objects.select_for_update().get(pk=inspection.pk)
    if row.submitted:
        raise Refused("This inspection is already submitted and cannot be changed.")
    return row


def _check_room(inspection, slot, attachment_unit):
    others = inspection.photos.all()
    if slot in SINGLE:  # a retake replaces, so it always fits
        others = others.exclude(slot=slot, attachment_unit=attachment_unit)
    if others.count() >= MAX_PHOTOS:
        raise Refused("This inspection has the most photos it can hold. Remove one first.")


@transaction.atomic
def add_photo(inspection, slot, upload, attachment_unit=None):
    _check_room(inspection, slot, attachment_unit)  # before the work of reading the picture
    full, small = as_jpeg(upload)
    _locked_draft(inspection)
    # Step 1 may have been changed while the picture was on its way.
    if attachment_unit and not inspection.attachments.filter(pk=attachment_unit.pk).exists():
        raise Refused("That attachment is not on this inspection.")
    _check_room(inspection, slot, attachment_unit)
    if slot in SINGLE:
        inspection.photos.filter(slot=slot, attachment_unit=attachment_unit).delete()
    photo = Photo(inspection=inspection, slot=slot, attachment_unit=attachment_unit)
    photo.image.save("photo.jpg", ContentFile(full), save=False)
    photo.thumbnail.save("small.jpg", ContentFile(small), save=False)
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


def escalations(inspection):
    """What the driver calls dispatch about straight away."""
    i = inspection
    found = []
    if not i.unit_id:
        found.append("the machine is not in the register")
    if i.unit_matches == Inspection.Match.NO:
        found.append("the sticker number and serial plate do not match")
    if i.attachments_match == Inspection.Match.NO:
        found.append("an attachment does not match the register")
    if i.attachments_missing:
        found.append("an attachment is missing")
    if i.attachments_other:
        found.append("an attachment is not in the register")
    if i.condition == Inspection.Condition.DAMAGE:
        found.append("damage or a defect")
    return found


def concerns(inspection):
    """What the office should look at first. Every returned machine is held either way."""
    found = [text[0].upper() + text[1:] for text in escalations(inspection)]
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
    unit = inspection.facts["unit"]
    return CHANNELS.get(unit["code"], "") if unit else ""


def _one_line(text, limit=200):
    """What somebody typed, made safe to paste into Discord: one line, cut short (a message holds
    2,000 characters), no mention that would ping, no field separator or hidden link."""
    line = " ".join(text.split())
    line = line if len(line) <= limit else line[: limit - 1] + "…"
    for found, put in (("@", "@\u200b"), ("<", "<\u200b"), ("|", "/"), ("](", "] (")):
        line = line.replace(found, put)
    return line


def _with_note(label, note):
    return f"{label}: {_one_line(note)}" if note.strip() else label


def _unit_line(i, unit):
    seen = _one_line(i.serial_seen)
    if not unit:
        return f"#{_one_line(i.unit_other)} / {seen} (plate; not in the register)"
    line = f"#{unit['number']} / {unit['serial']}"
    return f"{line} (plate reads {seen})" if seen else line


def _attachment_line(i, attachments):
    found = [f"#{a['number']} / {a['serial'] or 'serial not recorded'}" for a in attachments]
    parts = [", ".join(found) or "none"]
    if i.attachments_other:
        parts.append(f"not in register: {_one_line(i.attachments_other)}")
    if i.attachments_missing:
        parts.append(f"MISSING: {_one_line(i.attachments_missing)}")
    return "; ".join(parts)


def _match(i):
    answers = (("machine", i.unit_matches), ("attachments", i.attachments_match))
    wrong = [name for name, answer in answers if answer == Inspection.Match.NO]
    if wrong:
        return f"NO ({' and '.join(wrong)})"
    return "yes" if i.unit_id else "not checked (not in register)"


def discord_message(inspection, zone):
    """The team's "returned / inspection hold" update, filled in. `zone` is the business's."""
    i = inspection
    facts = i.facts
    when = timezone.localtime(i.returned_at, zone).strftime("%m/%d/%Y %H:%M %Z")
    fuel = i.get_fuel_display()
    if i.fuel_at_delivery is not None:
        fuel += f" (at delivery {i.get_fuel_at_delivery_display()})"
    meter = f"{i.meter_hours} h"
    if i.meter_at_delivery is not None:
        meter += f" (at delivery {i.meter_at_delivery} h)"
    action = "check hours and refund"
    if urgent := escalations(i):
        action = f"call dispatch ({', '.join(urgent)}), then {action}"
    lines = [
        f"Status: RETURNED / INSPECTION HOLD | Unit # / serial: {_unit_line(i, facts['unit'])}",
        f"Attachment # / serial: {_attachment_line(i, facts['attachments'])} | Return call #: "
        f"{_one_line(i.return_call)} | Driver: {_one_line(facts['driver'])}",
        f"Returned: {when} | Location: {_one_line(i.location)} | Sticker match: {_match(i)}",
        f"Cleanliness: {_with_note(i.get_cleanliness_display(), i.cleanliness_note)} | "
        f"Condition: {_with_note(i.get_condition_display(), i.damage_note)} | "
        f"Fuel: {fuel} | Meter: {meter}",
        f"Portal daily hours: pending | Photos: return call {_one_line(i.return_call)}, "
        f"portal inspection {i.pk}",
        f"Refund review: pending | Next action / owner / ETA: {action} / dispatcher / ETA pending",
    ]
    return "\n".join(lines)
