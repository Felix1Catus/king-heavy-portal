"""The single send gate: every outbound text or email goes through here (backend.md section 3).

`queue` makes the Message and its job in one transaction. The job asks gate.py, then the
provider, and records what happened.
"""

import logging

from django.db import transaction
from django.utils import timezone
from procrastinate.contrib.django import app

from apps.consent import services as consent
from apps.core import jobs, normalize
from apps.core.models import Channel, SiteSettings

from . import gate, handlers, providers, signals
from .models import Message
from .providers.base import Outcome, SendResult
from .segments import segments

logger = logging.getLogger(__name__)

Category = Message.Category
Status = Message.Status
MAX_ATTEMPTS = 5  # the first try and 4 retries, counted on the message over all its jobs


def queue(
    channel,
    category,
    to,
    key,
    body,
    *,
    subject="",
    system_key="",
    contact=None,
    chat_session=None,
):
    """The Message for `key`. The first call makes it and its job; later ones change nothing.

    An address that cannot be read is kept as typed: the gate blocks it, and the failure shows.
    """
    address = _address(channel, to)
    with transaction.atomic():
        message, new = Message.objects.get_or_create(
            idempotency_key=key,
            defaults={
                "channel": channel,
                "category": category,
                "to_address": address,
                "subject": subject[:200],
                "body": body,
                "segments": segments(body) if channel == Channel.SMS else 0,
                "system_key": system_key,
                "contact": contact,
                "chat_session": chat_session,
            },
        )
        if new:
            _defer(message)
    return message


def _address(channel, to):
    if channel == Channel.SMS:
        number = normalize.phone(to)
        address = number.e164 if number else None
    else:
        address = normalize.email(to)
    return address or str(to)[:254]


@transaction.atomic
def refuse(channel, category, to, key, reason, *, contact=None, chat_session=None):
    """Keep on record, as failed and never sent, a message that could not be made."""
    message, new = Message.objects.get_or_create(
        idempotency_key=key,
        defaults={
            "channel": channel,
            "category": category,
            "to_address": _address(channel, to),
            "contact": contact,
            "chat_session": chat_session,
        },
    )
    if new:
        _finish(message, Status.FAILED, reason)
    return message


def _defer(message, at=None):
    options = {
        "queue": "bulk" if message.category == Category.MARKETING else "alerts",
        "lock": f"message:{message.pk}",  # never two runs of one message at once
    }
    if at:
        options["schedule_at"] = at
    jobs.defer(send_message, opts=options, message_id=message.pk)


def _finish(message, status, reason=""):
    message.status, message.reason = status, reason[:60]
    message.save()
    signals.settled.send(Message, message=message)


@app.task(name="messaging.send_message", pass_context=True, retry=jobs.Ladder())
def send_message(context, message_id):
    """Safe to run again: the message's status says what is left to do."""
    last_job_try = context.job.attempts >= len(jobs.Ladder.DELAYS)
    message = _claim(message_id)
    if message is None:
        return
    try:
        result = providers.get(message.channel).send(message)  # outside any transaction
    except Exception as error:  # a provider should not raise; if one does, nothing is known
        logger.error("message %s: the provider raised %s", message_id, type(error).__name__)
        result = SendResult(Outcome.UNKNOWN, code="error")
    if _record(message_id, result, last_job_try):
        raise jobs.Transient(f"message {message_id}: not sent yet")
    for event in result.events:  # the fake's delivery reports
        handlers.on_status(event)


def _claim(message_id):
    """Mark the message as sending and return it, or None when it is not to be sent now."""
    with transaction.atomic(durable=True):
        m = Message.objects.select_for_update().filter(pk=message_id).first()
        if m is None:
            return None
        if m.status == Status.SENDING:  # an earlier run died during the call
            if m.category != Category.STAFF:
                return _finish(m, Status.UNKNOWN, "interrupted")
        elif m.status != Status.QUEUED:
            return None
        if m.attempts >= MAX_ATTEMPTS:
            return _finish(m, Status.FAILED, "gave_up")
        if m.category == Category.VISITOR:  # two workers must not both take the last of the hour
            consent.lock_address(m.channel, "visitor-cap")
        consent.lock_address(m.channel, m.to_address)  # an opt-out and a send never cross
        now = timezone.now()
        decision = gate.check(m, SiteSettings.load(), now)
        if isinstance(decision, gate.Block):
            return _finish(m, Status.BLOCKED, decision.why)
        if isinstance(decision, gate.Defer):
            m.status, m.not_before = Status.QUEUED, decision.until
            m.save()
            _defer(m, decision.until)
            return None
        m.status, m.claimed_at, m.attempts = Status.SENDING, now, m.attempts + 1
        m.save()
    return m


@transaction.atomic
def _record(message_id, result, last_job_try):
    """Write down what the provider answered. True when the job should try again."""
    m = Message.objects.select_for_update().get(pk=message_id)
    m.provider = result.provider
    m.provider_id = result.provider_id or m.provider_id
    if m.status != Status.SENDING:  # a status report got here first
        m.save()
        return False
    # A second staff alert beats a missed one; anything else that may have gone is not resent.
    again = result.outcome == Outcome.NOT_SENT or (
        result.outcome == Outcome.UNKNOWN and m.category == Category.STAFF
    )
    if again:
        if m.attempts >= MAX_ATTEMPTS or last_job_try:
            _finish(m, Status.FAILED, result.code or "gave_up")
            return False
        m.status, m.reason = Status.QUEUED, result.code[:60]
        m.save()
        return True
    if result.outcome == Outcome.ACCEPTED:
        m.sent_at = timezone.now()
        _finish(m, Status.SENT)
    elif result.outcome == Outcome.REJECTED:
        _finish(m, Status.FAILED, result.code)
        if result.code == handlers.STOPPED_BY_CARRIER:
            handlers.opt_out(m, consent.Reason.SMS_21610)
    else:
        _finish(m, Status.UNKNOWN, result.code)
    return False
