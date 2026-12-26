"""Run once after restoring a database, before any worker starts (backend.md section 11)."""

from django.core.management.base import BaseCommand

from apps.messaging import reconcile


class Command(BaseCommand):
    help = "Pause sending and drop queued customer messages after a database restore."

    def handle(self, *args, **options):
        blocked, unknown = reconcile.after_restore()
        self.stdout.write(
            f"Sending is paused. {blocked} waiting message(s) will not be sent and {unknown} "
            "may or may not have gone. Unpause under Company settings once you have checked."
        )
