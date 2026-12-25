"""Load Florida and Georgia ZIP codes from the GeoNames postal file.

The file is US.txt inside https://download.geonames.org/export/zip/US.zip: one ZIP a line, tab
separated (country, ZIP, place, state name, state code, ...). Loading again updates town and state
and keeps each ZIP's delivery zone. Nothing is ever removed.
"""

import re

from django.core.management.base import BaseCommand, CommandError

from apps.catalog.models import ZipCode

STATES = ("FL", "GA")


class Command(BaseCommand):
    help = "Load Florida and Georgia ZIP codes from a GeoNames postal file (US.txt)."

    def add_arguments(self, parser):
        parser.add_argument("path", help="path to US.txt")

    def handle(self, *args, path, **options):
        rows = {}
        try:
            with open(path, encoding="utf-8") as lines:
                for number, line in enumerate(lines, start=1):
                    columns = line.rstrip("\r\n").split("\t")
                    if len(columns) < 5:
                        raise CommandError(f"Line {number} is not from a GeoNames postal file.")
                    country, code, city, _, state = columns[:5]
                    if country == "US" and state in STATES and re.fullmatch(r"\d{5}", code):
                        rows.setdefault(code, ZipCode(zip=code, city=city, state=state))
        except (OSError, UnicodeDecodeError) as error:
            raise CommandError(f"The file cannot be read: {error}") from error
        if not rows:
            raise CommandError("No Florida or Georgia ZIP codes in that file; nothing changed.")
        ZipCode.objects.bulk_create(
            rows.values(),
            update_conflicts=True,
            unique_fields=["zip"],
            update_fields=["city", "state"],
        )
        self.stdout.write(f"Loaded {len(rows)} ZIP codes. Data from GeoNames (CC BY 4.0).")
