"""Messenger jobs: act on what arrived, send what is waiting, and notice chats left half done."""

import logging
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone
from procrastinate.contrib.django import app

from apps.core import jobs
from apps.core.models import SiteSettings
from apps.leads import alerts
from apps.leads.models import Lead

from . import client, service
from .models import MessengerEvent, MessengerReply, MessengerSettings, MessengerThread

log = logging.getLogger(__name__)

# Meta takes a reply up to 24 hours after the person last wrote.
TOO_LATE = timedelta(hours=23)
EVENTS_KEPT = timedelta(days=7)  # long enough to know a repeat delivery
REPLIES_KEPT = timedelta(days=30)
# Past this, nobody is waiting any more.
UNFINISHED_WITHIN = timedelta(days=2)

# Another app, such as the Page inbox, holds this conversation (Meta's error 10, subcode 2018300).
ANOTHER_APP = "meta_10_2018300"

TOLD = {
    "person": "A Messenger customer is asking for a person. Reply in your Page inbox.",
    "unfinished": "Somebody on Messenger stopped before giving a phone number. "
    "You can reply in your Page inbox.",
}


class Quickly(jobs.Ladder):
    """A chat reply that comes hours late is no use: try again within minutes."""

    DELAYS = (5, 30, 120, 600)


@app.task(name="messenger.process_event", queue="default", retry=Quickly())
def process_event(event_id):
    try:
        service.process(event_id)
    except Exception as error:  # the database, say: try again shortly
        log.error("messenger event %s: %s", event_id, type(error).__name__)
        raise jobs.Transient(f"messenger event {event_id}") from None


def ordered(name):
    """Jobs sharing this lock run one at a time and in order, a retried one included."""
    return {"lock": name, "lock_mode": "ordered"}


def defer_send(thread_id, seconds=0):
    """One sender at a time for a person, so their messages stay in order.

    A job that finds nothing waiting does nothing. There is no queueing lock: a job being
    retried would collide with one queued meanwhile.
    """
    opts = ordered(f"messenger-send:{thread_id}")
    if seconds:
        opts["schedule_in"] = {"seconds": seconds}
    jobs.defer(send_replies, opts=opts, thread_id=thread_id)


@app.task(name="messenger.send", queue="default", retry=Quickly(), pass_context=True)
def send_replies(context, thread_id):
    # The job's tries, not the reply's: with none left, a raise would strand what is waiting.
    may_wait = context.job.attempts < len(Quickly.DELAYS)
    thread = MessengerThread.objects.filter(pk=thread_id).first()
    if thread is None:
        return
    waiting = MessengerReply.objects.filter(thread=thread, status=MessengerReply.Status.QUEUED)
    while reply := waiting.order_by("pk").first():
        if reply.created_at < timezone.now() - TOO_LATE:
            _done(reply, "too_late")
            continue
        # Looked at again for each: it may have been switched off or paused since it was queued.
        thread.refresh_from_db()
        if not service.may_answer(thread, MessengerSettings.load()):
            _done(reply, "switched_off")
            continue
        result = client.send(thread.psid, reply.body)
        reply.attempts += 1
        if result.ok:
            _done(reply)
        elif result.retry and may_wait:
            reply.save(update_fields=["attempts"])
            raise jobs.Transient(f"messenger reply {reply.pk}: {result.error}")
        elif result.retry and reply.attempts <= len(Quickly.DELAYS):
            # This job has used its tries, this reply has not: a new job takes it up shortly.
            reply.save(update_fields=["attempts"])
            defer_send(thread.pk, seconds=Quickly.DELAYS[1])
            return
        else:
            log.warning("messenger reply %s not sent: %s", reply.pk, result.error)
            _done(reply, result.error)
            if result.error == ANOTHER_APP:
                _stand_back(thread)
            if _hopeless(result.error):
                waiting.update(status=MessengerReply.Status.FAILED, error=result.error[:80])


def _hopeless(error):
    """Nothing else waiting for this person can be sent either: no token, no permission, the
    24 hour window has passed, or they blocked the Page."""
    code = error.split("_")[:2]
    return error == "no_page_token" or code in (["meta", "10"], ["meta", "190"], ["meta", "551"])


def _stand_back(thread):
    quiet = timedelta(hours=MessengerSettings.load().quiet_hours)
    MessengerThread.objects.filter(pk=thread.pk).update(paused_until=timezone.now() + quiet)


def _done(reply, error=""):
    reply.status = MessengerReply.Status.FAILED if error else MessengerReply.Status.SENT
    reply.error = error[:80]
    reply.sent_at = None if error else timezone.now()
    reply.save(update_fields=["status", "error", "sent_at", "attempts"])


@app.task(name="messenger.tell_waiting", queue="alerts")
def tell_waiting(thread_id, reason):
    thread = MessengerThread.objects.filter(pk=thread_id).first()
    if thread is None:
        return
    site = SiteSettings.load()
    hour = timezone.now() - timedelta(hours=1)
    told = MessengerThread.objects.filter(told_at__gte=hour).count()
    # In the key of the alerts, so that being asked for again later is told again.
    when_told = f"{thread.told_at:%Y%m%d%H%M%S%f}" if thread.told_at else ""
    alerts.tell_team(
        f"{thread.pk}:{reason}:{when_told}",
        TOLD[reason],
        many=told > site.alert_bundle_over_per_hour,
    )


def unfinished(now=None):
    """The chats that went quiet without a phone number and have not been told of."""
    now = now or timezone.now()
    quiet = now - timedelta(minutes=SiteSettings.load().partial_lead_minutes)
    return MessengerThread.objects.filter(
        Q(paused_until=None) | Q(paused_until__lte=now),
        session__status="open",
        last_in_at__lte=quiet,
        last_in_at__gte=now - UNFINISHED_WITHIN,
        stopped=False,
        needs_person=False,
    )


@app.periodic(cron="* * * * *")
@app.task(name="messenger.sweep_unfinished", queue="alerts", queueing_lock="messenger_unfinished")
def sweep_unfinished(timestamp: int):
    config = MessengerSettings.load()
    if not config.alert_unfinished:
        return
    for thread in unfinished():
        if thread.told_session == thread.session_id or not service.may_answer(thread, config):
            continue
        if Lead.objects.filter(chat_session=thread.session_id).exists():
            continue  # the lead alerts cover it
        MessengerThread.objects.filter(pk=thread.pk).update(
            told_session=thread.session_id, told_at=timezone.now()
        )
        jobs.defer(tell_waiting, thread_id=thread.pk, reason="unfinished")


@app.periodic(cron="45 7 * * *")  # 02:45 or 03:45 in Jacksonville: the business is closed
@app.task(name="messenger.purge", queueing_lock="messenger_purge")
def purge(timestamp: int):
    """Delete what is no longer needed, and people not heard from within the retention time."""
    now = timezone.now()
    MessengerEvent.objects.filter(received_at__lt=now - EVENTS_KEPT).delete()
    MessengerReply.objects.filter(created_at__lt=now - REPLIES_KEPT).delete()
    months = SiteSettings.load().chat_retention_months
    before = now - timedelta(days=31 * months)
    MessengerThread.objects.filter(
        Q(last_in_at__lt=before) | Q(last_in_at=None, created_at__lt=before), tester=False
    ).delete()
