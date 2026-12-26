"""Load the machine and attachment registers from a CSV file.

Columns: kind (machine or attachment), number (on the sticker), model (the catalog code: 317g,
325g, 35p, bucket and so on; may be empty for an attachment), serial. The file holds business data
and is never committed. Running it again updates what changed and removes nothing; an empty cell of
an attachment keeps what is there.
"""

import csv

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.catalog.models import Attachment, Equipment
from apps.inspections.models import AttachmentUnit, Unit

COLUMNS = {"kind", "number", "model", "serial"}


def _catalog(model, code, line):
    try:
        return model.objects.get(code=code)
    except model.DoesNotExist:
        raise CommandError(f"Line {line}: there is no {code!r} in the catalog.") from None


def _load(row, line):
    kind = (row["kind"] or "").strip().lower()
    number = (row["number"] or "").strip()
    code = (row["model"] or "").strip().lower()
    if not number.isdigit():
        raise CommandError(f"Line {line}: {number!r} is not a sticker number.")
    if kind == "machine":
        unit = Unit.objects.filter(number=number).first() or Unit(number=int(number))
        unit.equipment = _catalog(Equipment, code, line)
    elif kind == "attachment":
        unit = AttachmentUnit.objects.filter(number=number).first()
        unit = unit or AttachmentUnit(number=int(number))
        if code:  # an empty cell keeps a type typed on screen
            unit.attachment = _catalog(Attachment, code, line)
    else:
        raise CommandError(f"Line {line}: kind must be machine or attachment, not {kind!r}.")
    serial = (row["serial"] or "").strip()
    if serial or kind == "machine":  # an empty cell keeps an attachment's serial typed on screen
        unit.serial = serial
    try:
        unit.full_clean()
    except ValidationError as error:
        raise CommandError(f"Line {line}: {' '.join(error.messages)}") from None
    unit.save()


class Command(BaseCommand):
    help = "Load the equipment register from a CSV file with the columns kind,number,model,serial."

    def add_arguments(self, parser):
        parser.add_argument("path")

    def handle(self, *args, path, **options):
        with open(path, newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            if not COLUMNS <= set(reader.fieldnames or []):
                raise CommandError("The first line must name the columns kind,number,model,serial.")
            with transaction.atomic():  # all of it, or nothing
                count = 0
                for count, row in enumerate(reader, start=1):
                    _load(row, count + 1)
        self.stdout.write(f"{count} rows loaded.")
