"""What people send us (backend.md section 5): STOP and its cousins, YES, and ordinary replies.

`on_inbound` is the one door: the webhooks, reconciliation and the fake all come through it, and a
message seen twice is taken once.
"""

import logging
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from procrastinate.contrib.django import app

from apps.accounts.models import User
from apps.consent import confirmations
from apps.consent import services as consent
from apps.consent.models import Suppression
from apps.contacts.models import ContactMethod
from apps.core import jobs, normalize
from apps.core.models import Channel, SiteSettings

from . import reply_address, send, signals
from .models import InboundMessage, Message, Template

logger = logging.getLogger(__name__)

Keyword = InboundMessage.Keyword
# The whole text, letters only, is one of these.
STOPS = frozenset(
    ("stop", "stopall", "stop all", "unsubscribe", "cancel", "end", "quit", "revoke", "optout")
) | {"opt out"}
# What Twilio answers itself, so that we send nothing for them.
TWILIO_STOPS = frozenset(
    ("stop", "stopall", "unsubscribe", "cancel", "end", "quit", "revoke", "optout")
)
STARTS = frozenset(("start", "unstop"))
HELPS = frozenset(("help", "info"))
# Sounds like "no": a person decides.
SOUNDS_LIKE_NO = re.compile(
    r"\b(stop|remove|do not|dont|don t|no more|wrong number|wrong person|not interested|"
    r"leave me alone|unsubscribe|opt out|opt me out|take me off|off (your|the) list|"
    r"lose my number|revoke|"
    r"(quit|cancel|end) (the |these |your )?"
    r"(texting|texts?|messag\w*|emails?|sending|contacting))\b"
)
# In an email's subject or first line. "stop" alone would catch "please stop by".
EMAIL_STOP = re.compile(
    r"\b(unsubscribe|remove me|opt out|stop (emailing|e mailing|sending|these|the emails))\b"
    r"|^please stop$"
)
REVIEW_DAYS = 10  # business days
RECENT = timedelta(days=14)
NOTICE = "messaging.notify_reply"


def _words(text):
    return re.sub(r"[^a-z]+", " ", str(text).casefold()).strip()


def _address(channel, raw):
    if channel == Channel.SMS:
        number = normalize.phone(raw)
        value = number.e164 if number else None
    else:
        value = normalize.email(raw)
    return value or str(raw).strip().casefold()[:254]


def _business_days_from(day, count):
    while count:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count -= 1
    return day


def _keyword(event):
    if event.automatic:
        return Keyword.AUTO
    words = _words(event.body)
    kind = event.opt_out_type.upper()
    if event.channel == Channel.EMAIL:
        lines = str(event.body).strip().splitlines()
        first = _words(lines[0]) if lines else ""
        subject = _words(event.subject).removeprefix("re ")
        if any(line in STOPS or EMAIL_STOP.search(line) for line in (subject, first) if line):
            return Keyword.STOP
        return Keyword.YES if words == "yes" else ""
    if words in STOPS or kind == "STOP":
        return Keyword.STOP
    if words == "yes":  # before START: YES confirms and never lifts a STOP
        return Keyword.YES
    if words in STARTS or kind == "START":
        return Keyword.START
    if words in HELPS or kind == "HELP":
        return Keyword.HELP
    return ""


def contact_for(channel, address):
    kind = ContactMethod.Kind.PHONE if channel == Channel.SMS else ContactMethod.Kind.EMAIL
    method = (
        ContactMethod.objects.filter(kind=kind, value=address).select_related("contact").first()
    )
    return method.contact if method else None


def our_own(channel, address, site):
    """A loop: mail or texts from our own sending addresses."""
    if channel == Channel.SMS:
        return address in (site.sms_from_alerts, site.sms_from_marketing)
    return address in (site.email_from_alerts, site.email_from_marketing)


@transaction.atomic
def on_inbound(event):
    """Store one message and act on it. Returns it, or None when it was already here."""
    channel = Channel(event.channel)
    address = _address(channel, event.from_address)
    site = SiteSettings.load()
    if not address or our_own(channel, address, site):
        return None
    consent.lock_address(channel, address)
    if (
        event.provider_id
        and InboundMessage.objects.filter(
            provider=event.provider, provider_id=event.provider_id
        ).exists()
    ):
        return None
    received = event.received_at or timezone.now()
    last = (
        Message.objects.filter(
            channel=channel,
            to_address=address,
            claimed_at__gt=received - RECENT,
            claimed_at__lte=received,  # nothing sent after it was written
        )
        .exclude(category__in=(Message.Category.STAFF, Message.Category.TEST))
        # What never arrived is not being answered. One waiting for a retry may also be locked by
        # a claim that wants our address lock.
        .exclude(
            status__in=(
                Message.Status.QUEUED,
                Message.Status.BLOCKED,
                Message.Status.FAILED,
                Message.Status.BOUNCED,
            )
        )
        .order_by("-claimed_at")
        .first()
    )
    # An email that answers our own reply address says which message it answers.
    answered = reply_address.read(event.to_address) if channel == Channel.EMAIL else None
    if answered:
        last = Message.objects.filter(pk=answered, channel=channel).first() or last
    try:
        with transaction.atomic():
            row = InboundMessage.objects.create(
                channel=channel,
                from_address=address,
                to_address=str(event.to_address)[:254],
                subject=event.subject[:200],
                body=event.body.replace("\x00", "")[:5000],
                provider=event.provider,
                provider_id=event.provider_id[:100],
                keyword=_keyword(event),
                contact=contact_for(channel, address) or (last.contact if answered else None),
                reply_to=last,
                received_at=received,
            )
    except IntegrityError:  # the same message from another address: the provider's id wins
        return None
    _act(row, event, site)
    signals.replied.send(InboundMessage, inbound=row)
    signing_up = (
        row.keyword == Keyword.YES
        and row.reply_to
        and row.reply_to.category == Message.Category.CONFIRMATION
    )
    if row.keyword in ("", Keyword.YES) and not signing_up:
        jobs.defer(notify_reply, inbound_id=row.pk)
    return row


def _act(row, event, site):
    if row.keyword == Keyword.STOP:
        _stop(row, event, site)
    elif row.keyword == Keyword.START:
        # One found late, by reconciliation, must not undo a STOP sent after it.
        later_stop = InboundMessage.objects.filter(
            channel=row.channel,
            from_address=row.from_address,
            keyword=Keyword.STOP,
            received_at__gt=row.received_at,
        )
        if not later_stop.exists():
            consent.lift_by_start(row.from_address, inbound=row)
    elif row.keyword == Keyword.YES:
        source = (
            consent.Source.SMS_REPLY if row.channel == Channel.SMS else consent.Source.EMAIL_LINK
        )
        if row.channel == Channel.SMS:
            confirmed = consent.confirm(row.channel, row.from_address, source, inbound=row)
            if confirmed:
                confirmations.welcome(confirmed)
    elif row.keyword == "" and SOUNDS_LIKE_NO.search(_words(f"{event.subject} {event.body}")):
        today = row.received_at.astimezone(ZoneInfo(site.business_tz)).date()
        row.review_due = _business_days_from(today, REVIEW_DAYS)
        row.save(update_fields=["review_due"])


def _addresses_saying_no(row):
    """Who a no stops: the sender, and the mailbox we wrote to if it was answered from another."""
    addresses = [row.from_address]
    if row.channel == Channel.EMAIL and row.reply_to and reply_address.read(row.to_address):
        addresses.append(row.reply_to.to_address)
    return list(dict.fromkeys(addresses))


def _stop(row, event, site):
    if row.channel == Channel.EMAIL:
        for address in _addresses_saying_no(row):
            consent.withdraw(
                row.channel,
                address,
                consent.Reason.EMAIL_UNSUBSCRIBE,
                consent.Scope.MARKETING,
                consent.Source.EMAIL_LINK,
                inbound=row,
                contact=row.contact,
            )
        return
    had = Suppression.objects.active(row.channel, row.from_address).filter(
        reason__in=consent.SMS_STOPS
    )
    already = had.exists()
    suppression = consent.withdraw(
        row.channel,
        row.from_address,
        consent.Reason.SMS_STOP,
        consent.Scope.ALL,
        consent.Source.SMS_REPLY,
        inbound=row,
        contact=row.contact,
    )
    twilio_answered = (
        event.opt_out_type.upper() == "STOP" or event.body.strip().casefold() in TWILIO_STOPS
    )
    if not (already or twilio_answered):
        _acknowledge(row, suppression)


def _acknowledge(row, suppression):
    template = Template.objects.filter(system_key=Template.Key.STOP_ACK).first()
    body = (
        template.body
        if template and "{" not in template.body
        else "King Heavy Equipment: You're unsubscribed and will get no more texts."
    )
    send.queue(
        row.channel,
        Message.Category.CONFIRMATION,
        row.from_address,
        f"stopack:{suppression.pk}",
        body,
        system_key=Template.Key.STOP_ACK,
        contact=row.contact,
        from_address=row.to_address,
    )


def replies_for(addresses=(), contact=None):
    """Everything received from these (channel, address) pairs, or filed under this contact."""
    found = Q(pk__in=[])
    if contact is not None:
        names = [contact.pk, *contact.merged_from.values_list("pk", flat=True)]
        found |= Q(contact_id__in=names)
        addresses = [*addresses, *((m.channel, m.value) for m in contact.methods.all())]
    for channel, address in addresses:
        if address:
            found |= Q(channel=channel, from_address=address)
    return InboundMessage.objects.filter(found)


@transaction.atomic
def decide(row, result, actor):
    """Staff say what a reply was: stop writing to them, not a no, or simply dealt with."""
    row = InboundMessage.objects.select_for_update().get(pk=row.pk)
    result = InboundMessage.Result(result)
    if result == InboundMessage.Result.OPTED_OUT:
        for address in _addresses_saying_no(row):
            consent.withdraw(
                row.channel,
                address,
                consent.Reason.MANUAL,
                consent.Scope.ALL,
                consent.Source.STAFF,
                actor=actor,
                inbound=row,
                contact=row.contact,
                detail="Asked in a reply",
            )
    elif row.review_result == InboundMessage.Result.OPTED_OUT:
        return row  # an opt-out is lifted on its own page, not undone here
    elif row.review_result == InboundMessage.Result.KEPT and result == InboundMessage.Result.DONE:
        return row  # "not a no" stays: "dealt with" would hold their offers again
    row.review_result, row.reviewed_at, row.reviewed_by = result, timezone.now(), actor
    row.save(update_fields=["review_result", "reviewed_at", "reviewed_by"])
    return row


def _staff_emails(site):
    emails = [
        *User.objects.filter(is_active=True, is_staff=True)
        .order_by("pk")
        .values_list("email", flat=True),
        *(site.alert_extra_emails or []),
    ]
    return list({a.strip().casefold(): a for a in emails if a}.values())


@app.task(name=NOTICE, queue="alerts")
def notify_reply(inbound_id):
    """Email the team about a reply. Past the hourly threshold, one summary for the hour."""
    from django.conf import settings
    from django.urls import reverse

    row = InboundMessage.objects.filter(pk=inbound_id).select_related("contact").first()
    if row is None or row.reviewed_at:
        return
    site = SiteSettings.load()
    hour_ago = timezone.now() - timedelta(hours=1)
    recent = InboundMessage.objects.answers().filter(received_at__gte=hour_ago).count()
    if recent > site.alert_bundle_over_per_hour:
        key = f"reply:bundle:{timezone.now():%Y%m%d%H}"
        subject = "Many replies from customers this hour"
        link = settings.PUBLIC_BASE_URL + reverse("admin:messaging_inboundmessage_changelist")
        body = f"More replies came in than are emailed one by one. See them all: {link}"
    else:
        key = f"reply:{row.pk}"
        who = str(row.contact) if row.contact else row.from_address
        subject = " ".join(f"Reply from {who}".split())
        link = settings.PUBLIC_BASE_URL + reverse(
            "admin:messaging_inboundmessage_change", args=[row.pk]
        )
        look = (
            "\n\nIt may be asking us to stop, so they get no offers until you decide."
            if row.review_due
            else ""
        )
        words = row.body[:1000] or "(no words)"
        offer = row.reply_to.campaign if row.reply_to else None
        about = f"\n\nAnswering your campaign: {offer.name}" if offer else ""
        body = f"{who} ({row.from_address}) wrote:\n\n{words}{look}{about}\n\n{link}"
    for address in _staff_emails(site):
        send.queue(
            Channel.EMAIL,
            Message.Category.STAFF,
            address,
            f"{key}:{address}"[:400],
            body,
            subject=subject,
        )
