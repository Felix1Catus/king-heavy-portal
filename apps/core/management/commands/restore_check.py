"""After a restore (platform.md section 8): is the database usable, how old is its data, and do the
field keys open the saved provider keys? Prints counts, times and key names, never a value.
"""

from datetime import timedelta

from cryptography.fernet import InvalidToken
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import Max
from django.utils import timezone

from apps.core import secrets
from apps.core.models import ActivityEvent, Heartbeat, Secret


def in_recovery():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_is_in_recovery()")
        return cursor.fetchone()[0]


class Command(BaseCommand):
    help = "Check a restored database: row counts, data age, and that a saved secret decrypts."

    def handle(self, *args, **options):
        if in_recovery():
            raise CommandError("The database is still replaying WAL. Run this again in a minute.")

        for model in apps.get_models():
            if model._meta.app_config.name.startswith("apps."):
                self.stdout.write(f"{model._base_manager.count():>8}  {model._meta.label}")

        # The workers write a heartbeat every minute, so theirs dates the last thing restored.
        workers = Heartbeat.objects.exclude(name="basebackup")
        self.newest("activity", ActivityEvent.objects.aggregate(at=Max("ts"))["at"])
        self.newest("worker heartbeat", workers.aggregate(at=Max("at"))["at"])

        names = list(Secret.objects.values_list("name", flat=True))
        if not names:
            raise CommandError(
                "No provider key is saved, so nothing shows these field keys are right."
            )
        for name in names:
            try:
                secrets.get(name)
            except InvalidToken:
                raise CommandError(f"The field keys do not open the saved {name}.") from None
        self.stdout.write(f"The field keys open every saved provider key: {', '.join(names)}.")

    def newest(self, what, at):
        if at is None:
            self.stdout.write(f"Newest {what}: none")
            return
        minutes = (timezone.now() - at) // timedelta(minutes=1)
        self.stdout.write(f"Newest {what}: {at:%Y-%m-%d %H:%M} UTC, {minutes} min ago")
