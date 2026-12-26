"""What a provider reports: the events, and how a delivery report is applied (backend.md
section 9). Replies are applied in inbound.py.
"""

from dataclasses import dataclass
from datetime import datetime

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
    status: str  # sent, delivered, failed or bounced; empty when the report changes no status
    code: str = ""
    # A consent.services.Reason when the address must not be written to again. The provider's
    # adapter decides: a soft bounce is not one.
    opt_out: str = ""
    # The channel and address it is about, so that an opt-out is kept even when no message of
    # ours matches.
    channel: str = ""
    recipient: str = ""


@dataclass(frozen=True)
class InboundEvent:
    provider: str
    provider_id: str
    channel: str
    from_address: str
    to_address: str = ""
    subject: str = ""
    body: str = ""
    opt_out_type: str = ""  # Twilio's Advanced Opt-Out: STOP, START or HELP
    automatic: bool = False  # an out-of-office or other machine's answer
    received_at: datetime | None = None


def twilio_status(value):
    """Twilio's word for a message's state as ours, or None for one that says nothing."""
    return {
        "sent": "sent",
        "delivered": "delivered",
        "read": "delivered",
        "undelivered": "failed",
        "failed": "failed",
    }.get(str(value or "").lower())


def withdraw_address(channel, address, reason, contact=None):
    """An opt-out the provider reports. Unsubscribing stops offers only."""
    source = consent.Source.SMS_REPLY if channel == "sms" else consent.Source.EMAIL_LINK
    unsubscribed = reason == consent.Reason.EMAIL_UNSUBSCRIBE
    scope = consent.Scope.MARKETING if unsubscribed else consent.Scope.ALL
    consent.withdraw(channel, address, reason, scope, source, contact=contact)


def opt_out(message, reason):
    withdraw_address(message.channel, message.to_address, reason, message.contact)


@transaction.atomic
def on_status(event):
    """Apply one report. False when it names no message of ours."""
    rows = Message.objects.select_for_update()
    if event.message_pk:
        m = rows.filter(pk=event.message_pk).first()
    elif event.provider_id:
        m = rows.filter(provider=event.provider, provider_id=event.provider_id).first()
    else:
        m = None
    reason = event.opt_out or (consent.Reason.SMS_21610 if event.code == STOPPED_BY_CARRIER else "")
    if reason:  # withdraw is safe to repeat
        if m is not None:
            opt_out(m, reason)
        elif event.channel and event.recipient:
            withdraw_address(event.channel, event.recipient, reason)
    if m is None:
        return False
    if not event.status:
        return True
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
