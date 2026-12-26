"""Catching up with what a provider did, after an outage or a restore (backend.md section 8)."""

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.consent import services as consent
from apps.consent.models import Suppression
from apps.core import activity, jobs
from apps.core.models import Heartbeat, SiteSettings

from . import campaigns, events, handlers, inbound, providers, send
from .handlers import InboundEvent
from .models import Message, ProviderEvent

logger = logging.getLogger(__name__)

TWILIO_MARK = "reconcile_twilio"  # a Heartbeat row: when the last run that succeeded began
OVERLAP = timedelta(minutes=15)
FIRST_LOOK_BACK = timedelta(hours=24)
QUEUED_TOO_LONG = timedelta(minutes=10)
SENDING_TOO_LONG = timedelta(minutes=15)
EVENT_RETRY_AFTER = timedelta(minutes=1)
EVENT_GIVE_UP = timedelta(days=7)
EVENTS_KEPT = timedelta(days=30)
# Postmark's reason for refusing an address, as ours.
POSTMARK_REASONS = {
    "HardBounce": consent.Reason.HARD_BOUNCE,
    "SpamComplaint": consent.Reason.COMPLAINT,
    "ManualSuppression": consent.Reason.EMAIL_UNSUBSCRIBE,
}


def texts_since_last_time():
    """Read back what Twilio has, so that a STOP sent while the portal was down is found."""
    started = timezone.now()
    mark = Heartbeat.objects.filter(name=TWILIO_MARK).first()
    since = mark.at - OVERLAP if mark else started - FIRST_LOOK_BACK
    found = providers.get("sms").fetch_since(since)
    if found is None:
        return  # no keys, or the fake: there is no record to read, and the mark stays
    failed = False
    for event in found:
        try:
            if isinstance(event, InboundEvent):
                inbound.on_inbound(event)
            else:
                handlers.on_status(event)
        except Exception as error:  # the others must still be read
            logger.error("reconcile: %s on %s", type(error).__name__, event.provider_id)
            failed = True
    if not failed:
        Heartbeat.objects.update_or_create(name=TWILIO_MARK, defaults={"at": started})


def email_suppressions():
    """Take over everybody Postmark refuses to write to."""
    for _stream, address, word, when in providers.get("email").suppressions() or ():
        reason = POSTMARK_REASONS.get(word)
        address = str(address).strip().casefold()
        if not (reason and address):
            continue
        # One lifted here since Postmark recorded it stays lifted.
        recorded = parse_datetime(when) if when else None
        if (
            recorded
            and Suppression.objects.filter(
                channel="email", address=address, reason=reason, lifted_at__gt=recorded
            ).exists()
        ):
            continue
        if Suppression.objects.active("email", address).filter(reason=reason).exists():
            continue
        handlers.withdraw_address("email", address, reason)


def lifted(sender, suppression, **kwargs):
    """consent.signals.lifted receiver: Postmark keeps its own list, so tell it too."""
    reasons = (consent.Reason.EMAIL_UNSUBSCRIBE, consent.Reason.HARD_BOUNCE)
    if suppression.channel == "email" and suppression.reason in reasons:
        jobs.defer(unsuppress_email, suppression_id=suppression.pk)


@app.task(name="messaging.unsuppress_email", retry=jobs.Ladder())
def unsuppress_email(suppression_id):
    row = Suppression.objects.filter(pk=suppression_id, lifted_at__isnull=False).first()
    if row is None or Suppression.objects.active("email", row.address).exists():
        return  # opted out again since
    bounce = row.reason == consent.Reason.HARD_BOUNCE
    streams = ("outbound", "broadcast") if bounce else ("broadcast",)
    try:
        providers.get("email").unsuppress(row.address, streams)
    except Exception as error:  # never the address in a log
        raise jobs.Transient(f"suppression {row.pk}: {type(error).__name__}") from None


def redo_events():
    now = timezone.now()
    waiting = ProviderEvent.objects.filter(
        processed_at=None,
        received_at__lt=now - EVENT_RETRY_AFTER,
        received_at__gt=now - EVENT_GIVE_UP,
    )
    for pk in list(waiting.order_by("pk").values_list("pk", flat=True)[:200]):
        try:
            events.process(pk)
        except Exception as error:
            logger.warning("provider event %s failed again: %s", pk, type(error).__name__)
    ProviderEvent.objects.filter(
        processed_at__isnull=False, received_at__lt=now - EVENTS_KEPT
    ).delete()


def sweep():
    """Give a job back to a message that lost its own. One that gave up has failed, so is not
    here, and one that died mid-send is marked unknown by its job, never sent twice (staff alerts
    excepted: a repeat beats a miss)."""
    now = timezone.now()
    stuck = list(
        Message.objects.filter(status=Message.Status.QUEUED, created_at__lt=now - QUEUED_TOO_LONG)
        .exclude(not_before__gt=now - QUEUED_TOO_LONG)
        .values_list("pk", flat=True)
    )
    stuck += Message.objects.filter(
        status=Message.Status.SENDING, claimed_at__lt=now - SENDING_TOO_LONG
    ).values_list("pk", flat=True)
    if not stuck:
        return
    live = set(
        ProcrastinateJob.objects.filter(
            lock__in=[f"message:{pk}" for pk in stuck], status__in=("todo", "doing")
        ).values_list("lock", flat=True)
    )
    for message in Message.objects.filter(pk__in=stuck):
        if f"message:{message.pk}" not in live:
            send.defer(message)


@transaction.atomic
def after_restore():
    """A restored database is behind: pause everything, and drop what was waiting to go to
    customers, because it may have gone already. Returns (blocked, unknown) counts.

    Every campaign that had not finished is cancelled: nothing resumes it.
    """
    SiteSettings.load()
    SiteSettings.objects.filter(pk=1).update(
        sending_paused=True, paused_reason="Database restored: check, then unpause"
    )
    campaigns.cancel_for_restore()
    theirs = Message.objects.exclude(category=Message.Category.STAFF).select_for_update()
    blocked = list(theirs.filter(status=Message.Status.QUEUED))
    for message in blocked:
        send.finish(message, Message.Status.BLOCKED, "restore")
    unknown = list(theirs.filter(status=Message.Status.SENDING))
    for message in unknown:
        send.finish(message, Message.Status.UNKNOWN, "restore")
    # The Twilio mark came back with the database, so the next run reads from there.
    activity.log("messaging.after_restore", blocked=len(blocked), unknown=len(unknown))
    return len(blocked), len(unknown)


@app.periodic(cron="*/5 * * * *")
@app.task(name="messaging.reconcile_twilio", queueing_lock="reconcile_twilio")
def reconcile_twilio(timestamp: int):
    texts_since_last_time()


@app.periodic(cron="23 * * * *")
@app.task(name="messaging.reconcile_postmark", queueing_lock="reconcile_postmark")
def reconcile_postmark(timestamp: int):
    email_suppressions()


@app.periodic(cron="*/2 * * * *")
@app.task(name="messaging.reprocess_events", queueing_lock="reprocess_events")
def reprocess_events(timestamp: int):
    redo_events()


@app.periodic(cron="*/5 * * * *")
@app.task(name="messaging.sweep_messages", queueing_lock="sweep_messages")
def sweep_messages(timestamp: int):
    sweep()
