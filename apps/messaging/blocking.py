"""An opt-out stops what is already waiting, at once. The gate would refuse it anyway."""

from apps.consent.models import Suppression

from . import send
from .models import Message


def block_waiting(sender, suppression, **kwargs):
    """consent.signals.withdrawn receiver, inside the opt-out's transaction."""
    rows = Message.objects.filter(
        channel=suppression.channel,
        to_address=suppression.address,
        status=Message.Status.QUEUED,
    ).exclude(system_key="stop_ack")
    why = "opted_out"
    if suppression.scope != Suppression.Scope.ALL:
        rows, why = rows.filter(category=Message.Category.MARKETING), "unsubscribed"
    # One being claimed right now is skipped, not waited for: its claim takes the address lock
    # after us and reads the opt-out. Waiting here could deadlock.
    for message in rows.select_for_update(skip_locked=True, of=("self",)):
        send.finish(message, Message.Status.BLOCKED, why)
