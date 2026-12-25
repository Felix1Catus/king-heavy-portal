"""What a provider reports about a message (backend.md section 9).

Replies (on_inbound, InboundMessage) come with the webhooks and STOP handling, tasks B14 to B16.
"""

from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from apps.consent import services as consent

from . import signals
from .models import Message

Status = Message.Status
STOPPED_BY_CARRIER = "21610"
# Reports come late and out of order: a status only moves forward.
_RANK = {
    Status.QUEUED: 0,
    Status.SENDING: 1,
    Status.UNKNOWN: 2,
    Status.SENT: 3,
    Status.DELIVERED: 4,
    Status.FAILED: 4,
    Status.BOUNCED: 4,
}


@dataclass(frozen=True)
class StatusEvent:
    provider: str
    provider_id: str
    message_pk: int | None
    status: str  # sent, delivered, failed or bounced
    code: str = ""
    # A consent.services.Reason when the address must not be written to again. The provider's
    # adapter decides: a soft bounce is not one.
    opt_out: str = ""


def opt_out(message, reason):
    source = consent.Source.SMS_REPLY if message.channel == "sms" else consent.Source.EMAIL_LINK
    consent.withdraw(
        message.channel,
        message.to_address,
        reason,
        consent.Scope.ALL,
        source,
        contact=message.contact,
    )


@transaction.atomic
def on_status(event):
    """Apply one report. False when it names no message of ours."""
    rows = Message.objects.select_for_update()
    if event.message_pk:
        m = rows.filter(pk=event.message_pk).first()
    else:
        m = rows.filter(provider=event.provider, provider_id=event.provider_id).first()
    if m is None:
        return False
    reason = event.opt_out or (consent.Reason.SMS_21610 if event.code == STOPPED_BY_CARRIER else "")
    if reason:  # withdraw is safe to repeat
        opt_out(m, reason)
    status = Status(event.status)
    # A blocked message never left, so nothing can be reported about it.
    if m.status != Status.BLOCKED and _RANK[status] > _RANK[m.status]:
        m.status, m.reason = status, event.code[:60]
        m.provider, m.provider_id = event.provider, event.provider_id or m.provider_id
        m.sent_at = m.sent_at or timezone.now()
        if status == Status.DELIVERED:
            m.delivered_at = timezone.now()
        m.save()
        signals.settled.send(Message, message=m)
    return True
