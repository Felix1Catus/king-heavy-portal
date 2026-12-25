from django.core.management.base import BaseCommand

from apps.core import secrets


class Command(BaseCommand):
    help = "Encrypt every stored key again with the first key in FIELD_ENCRYPTION_KEYS."

    def handle(self, *args, **options):
        self.stdout.write(f"{secrets.rotate()} provider key(s) encrypted again.")
