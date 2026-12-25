from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.core.models import Heartbeat


class Command(BaseCommand):
    help = "Record that something outside the app has just happened, for the health checks."

    def add_arguments(self, parser):
        parser.add_argument("name", choices=["basebackup"])  # the workers write their own

    def handle(self, *args, name, **options):
        Heartbeat.objects.update_or_create(name=name, defaults={"at": timezone.now()})
