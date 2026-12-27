"""Campaigns: who gets one, what they are told beforehand, and sending it (tasks D3, D5, D6).

Nothing here sends. Each person's Message is made by send.queue and passes the gate when its turn
comes; a campaign only chooses, queues and keeps the count.

"Never twice to one person" rests on the database: one Recipient for each contact and address of a
campaign, one Message for the key camp:{campaign}:{address}, and a send that was interrupted ends
as unknown and is not tried again.
"""

import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from procrastinate.contrib.django import app

from apps.consent.models import Suppression
from apps.contacts.filters import UnknownFilter, filtered, group_contacts
from apps.contacts.models import Contact, ContactMethod, Group
from apps.core import activity, jobs
from apps.core.models import Channel, Secret, SiteSettings, TestAddress

from . import gate, marketing, send
from .models import Campaign, InboundMessage, Message, Recipient
from .render import render_subject
from .segments import segments

logger = logging.getLogger(__name__)

Status = Campaign.Status
BATCH = 200  # at least this many of a campaign wait in the queue at a time
ATTRIBUTED = timedelta(days=14)  # an opt-out this soon after an offer is counted against it
SAMPLE = {"first_name": "Sam", "name": "Sam Example"}


class NotAllowed(Exception):
    """In plain words, why the campaign cannot do that."""


# Who


def audience_contacts(audience):
    """The contacts a campaign's choices name: any of the groups or tags, or everyone; then
    narrowed by where they came from and when they were added. No choice names nobody."""
    everyone = Contact.objects.filter(merged_into=None)
    chosen = everyone
    if not audience.get("everyone"):
        named = Q(pk__in=[])
        for group in Group.objects.filter(pk__in=audience.get("groups") or []):
            named |= Q(pk__in=group_contacts(group).values("pk"))
        if tags := audience.get("tags"):
            named |= Q(pk__in=everyone.filter(tags__name__in=tags).values("pk"))
        chosen = everyone.filter(named)
    narrow = {
        name: audience[name]
        for name in ("source", "created_after", "created_before")
        if audience.get(name)
    }
    return filtered(narrow, chosen) if narrow else chosen


def _values(contact):
    def tidy(text):
        return " ".join(text.split())[:40]

    return {
        "first_name": tidy(contact.first_name),
        "name": tidy(f"{contact.first_name} {contact.last_name}"),
    }


@dataclass
class Row:
    contact: Contact
    address: str
    values: dict
    body: str
    why: str = ""  # why left out; empty when they get it
    later: bool = False  # gets it, but not this minute (hours or a pause)


@dataclass
class Evaluation:
    """What would happen if the campaign started now, by the gate's own answers."""

    rows: list = field(default_factory=list)
    no_address: list = field(default_factory=list)  # contacts with no phone, or no email
    said_yes: int = 0

    @property
    def chosen(self):
        return len(self.rows) + len(self.no_address)

    @property
    def receiving(self):
        return [row for row in self.rows if not row.why]

    def left_out(self):
        """{why: [contacts]}"""
        found = {}
        for row in self.rows:
            if row.why:
                found.setdefault(row.why, []).append(row.contact)
        if self.no_address:
            found["no_address"] = self.no_address
        return found


def evaluate(campaign, site=None, now=None):
    site = site or SiteSettings.load()
    now = now or timezone.now()
    kind = ContactMethod.Kind.PHONE if campaign.channel == Channel.SMS else ContactMethod.Kind.EMAIL
    contacts = list(audience_contacts(campaign.audience).order_by("pk"))
    methods = {}
    found = ContactMethod.objects.filter(kind=kind, contact_id__in=[c.pk for c in contacts])
    for method in found.order_by("-is_primary", "pk"):
        methods.setdefault(method.contact_id, []).append(method)
    addresses = [m.value for own in methods.values() for m in own]
    facts = gate.Preloaded(campaign.channel, addresses, now)

    result = Evaluation()
    for contact in contacts:
        own = methods.get(contact.pk)
        if not own:
            result.no_address.append(contact)
            continue
        values = _values(contact)
        body = marketing.body_for(campaign.channel, campaign.body, values, site)
        # The primary one first; another of theirs only if it can be written to and that cannot.
        tried = []
        for method in own:
            why, later = "marked_bad", False
            if method.status == ContactMethod.Status.OK:
                message = Message(
                    channel=campaign.channel,
                    category=Message.Category.MARKETING,
                    to_address=method.value,
                    contact=contact,
                    body=body,
                )
                decision = gate.check(message, site, now, facts)
                why = decision.why if isinstance(decision, gate.Block) else ""
                later = isinstance(decision, gate.Defer)
            tried.append(Row(contact, method.value, values, body, why, later))
            if not why:
                break
        result.rows.append(tried[-1] if not tried[-1].why else tried[0])
        result.said_yes += any(facts.confirmed(campaign.channel, m.value) for m in own)
    return result


def cost(campaign, evaluation, site):
    """What the texts would cost. Email has no price per message here."""
    receiving = evaluation.receiving
    if campaign.channel != Channel.SMS:
        return {"messages": len(receiving)}
    parts = sum(segments(row.body) for row in receiving)
    dollars = (site.sms_segment_cost * parts).quantize(Decimal("0.01"))
    return {"messages": len(receiving), "segments": parts, "dollars": str(dollars)}


def blockers(campaign, evaluation, site):
    """What stops the whole campaign, in plain words. Empty: it may be sent."""
    found = []
    if campaign.channel == Channel.SMS:
        if not (site.marketing_sms_enabled and site.twilio_service_marketing):
            found.append(
                "Offer texts are not switched on yet. The phone carriers must approve your "
                "marketing registration first; then an Admin types the Twilio messaging service "
                "for offers under Connect your accounts and switches marketing texts on in "
                "Company settings."
            )
    else:
        if not settings.MARKETING_EMAIL_ENABLED:
            found.append("Offer emails are switched off on the server.")
        if settings.PROVIDER_EMAIL != "fake" and not (
            site.email_from_marketing
            and Secret.objects.filter(name=Secret.Name.POSTMARK_SERVER_TOKEN).exists()
        ):
            found.append(
                "Save the Postmark key and the marketing sender email before sending offers."
            )
        if not (site.legal_name and site.postal_address):
            found.append(
                "Add the company's legal name and postal address under Connect your accounts."
            )
        if not campaign.subject.strip():
            found.append("The email needs a subject.")
    if not campaign.body.strip():
        found.append("There is no message yet.")
    if not evaluation.chosen:
        found.append("Nobody is chosen. Pick a group, a tag or everyone.")
    elif not evaluation.receiving:
        found.append("Nobody chosen can receive it. See below why, and what to do.")
    return found


# The steps of a campaign's life. Each takes the row lock, so that two presses do one thing.


def _locked(campaign, *allowed, words):
    row = Campaign.objects.select_for_update().get(pk=getattr(campaign, "pk", campaign))
    if row.status not in allowed:
        raise NotAllowed(words)
    return row


@transaction.atomic
def schedule(campaign, actor, *, approved, when=None):
    """Approve a draft and send it now, or at `when`."""
    row = _locked(campaign, Status.DRAFT, words="This campaign has already been sent or booked.")
    if not approved:
        raise NotAllowed("Tick the box to say the wording is approved.")
    now = timezone.now()
    if when and when <= now:
        raise NotAllowed("That time has passed. Choose a later one.")
    site = SiteSettings.load()
    try:
        evaluation = evaluate(row, site, now)
    except UnknownFilter as error:
        raise NotAllowed(
            f"A chosen group has a saved filter that cannot be read: {error}"
        ) from None
    if found := blockers(row, evaluation, site):
        raise NotAllowed(" ".join(found))
    row.status, row.scheduled_at = Status.SCHEDULED, when or now
    row.approved_by = actor
    row.estimate = cost(row, evaluation, site)
    row.save()
    activity.log(
        "campaign.scheduled" if when else "campaign.sent",
        actor=actor,
        obj=row,
        **row.estimate,
    )
    options = {"lock": f"campaign:{row.pk}"}
    if when:
        options["schedule_at"] = when
    jobs.defer(start_campaign, opts=options, campaign_id=row.pk)
    return row


@transaction.atomic
def unschedule(campaign, actor):
    """Back to a draft, to change it, while nothing has started."""
    row = _locked(campaign, Status.SCHEDULED, words="Only a campaign still waiting can be changed.")
    row.status, row.scheduled_at, row.approved_by = Status.DRAFT, None, None
    row.save()
    activity.log("campaign.unscheduled", actor=actor, obj=row)
    return row


@transaction.atomic
def pause(campaign, actor):
    row = _locked(campaign, Status.SCHEDULED, Status.SENDING, words="There is nothing to pause.")
    row.status = Status.PAUSED
    row.save()
    activity.log("campaign.paused", actor=actor, obj=row)
    return row


@transaction.atomic
def resume(campaign, actor):
    """Carry on. A message already waiting goes within a quarter of an hour."""
    row = _locked(campaign, Status.PAUSED, words="This campaign is not paused.")
    row.status = Status.SENDING if row.started_at else Status.SCHEDULED
    row.save()
    activity.log("campaign.resumed", actor=actor, obj=row)
    return row


@transaction.atomic
def cancel(campaign, actor):
    """Stop for good. What has gone has gone; nothing else goes."""
    row = _locked(
        campaign,
        Status.SCHEDULED,
        Status.SENDING,
        Status.PAUSED,
        words="There is nothing to cancel.",
    )
    _end(row, "cancelled")
    waiting = row.messages.filter(status=Message.Status.QUEUED)
    # One being claimed right now is skipped: its own claim reads the cancellation or has sent.
    for message in waiting.select_for_update(skip_locked=True, of=("self",)):
        send.finish(message, Message.Status.BLOCKED, "cancelled")
    activity.log("campaign.cancelled", actor=actor, obj=row)
    return row


def _end(row, why):
    row.status, row.finished_at = Status.CANCELLED, timezone.now()
    row.save()
    row.recipients.filter(status__in=(Recipient.Status.PENDING, Recipient.Status.QUEUED)).update(
        status=Recipient.Status.SKIPPED, skip_reason=why
    )


@transaction.atomic
def cancel_for_restore():
    """reconcile.after_restore: a campaign in a restored database may have gone already."""
    unfinished = Campaign.objects.exclude(status__in=(Status.DONE, Status.CANCELLED))
    for row in unfinished.select_for_update():
        _end(row, "restore")


# Sending


def start(campaign_id):
    """Fix the audience of a campaign that is due, then queue its first batch. Safe to repeat."""
    with transaction.atomic():
        row = Campaign.objects.select_for_update().filter(pk=campaign_id).first()
        if row is None or row.status != Status.SCHEDULED or row.scheduled_at > timezone.now():
            return
        site = SiteSettings.load()
        if site.sending_paused:
            return  # the minute's run starts it once sending is on again
        try:
            rows = evaluate(row, site).rows
        except UnknownFilter:
            row.status = Status.PAUSED
            row.save()
            activity.log("campaign.paused", obj=row, why="a group's saved filter cannot be read")
            return
        Recipient.objects.bulk_create(
            [
                Recipient(
                    campaign=row,
                    contact=found.contact,
                    address=found.address,
                    context=found.values,
                    status=Recipient.Status.SKIPPED if found.why else Recipient.Status.PENDING,
                    skip_reason=found.why,
                )
                for found in rows
            ],
            batch_size=BATCH,
        )
        row.status, row.started_at = Status.SENDING, timezone.now()
        row.save()
    pump(campaign_id)


@transaction.atomic
def pump(campaign_id):
    """Queue the next messages of a campaign that is sending; finish it when none are left."""
    row = Campaign.objects.select_for_update().filter(pk=campaign_id).first()
    if row is None or row.status != Status.SENDING:
        return
    site = SiteSettings.load()
    rate = site.sms_per_second if row.channel == Channel.SMS else site.email_per_second
    queued = row.recipients.filter(status=Recipient.Status.QUEUED).count()
    room = max(BATCH, rate * 90) - queued
    pending = row.recipients.filter(status=Recipient.Status.PENDING).order_by("pk")
    batch = []
    if room > 0 and not site.sending_paused:
        batch = list(pending.select_related("contact").select_for_update(of=("self",))[:room])
    for person in batch:
        person.message = send.queue(
            row.channel,
            Message.Category.MARKETING,
            person.address,
            f"camp:{row.pk}:{person.address}",
            marketing.body_for(row.channel, row.body, person.context, site),
            subject=render_subject(row.subject, person.context),
            contact=person.contact,
            campaign=row,
        )
        person.status = Recipient.Status.QUEUED
    Recipient.objects.bulk_update(batch, ["message", "status"], batch_size=BATCH)
    left = row.recipients.filter(status__in=(Recipient.Status.PENDING, Recipient.Status.QUEUED))
    if not left.exists():
        row.status, row.finished_at = Status.DONE, timezone.now()
        row.save()
        activity.log("campaign.finished", obj=row)


def pump_all():
    """Start whatever is due and carry on whatever is sending, lost jobs or not."""
    due = Campaign.objects.filter(status=Status.SCHEDULED, scheduled_at__lte=timezone.now())
    sending = Campaign.objects.filter(status=Status.SENDING)
    steps = [(start, pk) for pk in due.values_list("pk", flat=True)]
    steps += [(pump, pk) for pk in sending.values_list("pk", flat=True)]
    for step, pk in steps:
        try:
            step(pk)
        except Exception as error:  # one broken campaign must not hold up the others
            logger.error("campaign %s: %s", pk, type(error).__name__)


@app.task(name="messaging.start_campaign")
def start_campaign(campaign_id):
    start(campaign_id)


@app.periodic(cron="*/1 * * * *")
@app.task(name="messaging.pump_campaigns", queueing_lock="pump_campaigns")
def pump_campaigns(timestamp: int):
    pump_all()


# A test send


def destinations(channel, user, site):
    """[(address, whose)]: the person pressing the button, the test list and the main number."""
    mine = user.mobile if channel == Channel.SMS else user.email
    found = {mine: "Me"} if mine else {}
    for entry in TestAddress.objects.filter(channel=channel):
        found.setdefault(entry.address, entry.label or "Test list")
    if channel == Channel.SMS and site.alert_main_number:
        found.setdefault(site.alert_main_number, "Main number")
    return list(found.items())


@transaction.atomic
def send_test(campaign, actor, to):
    """One copy to ourselves, with a chosen person's name in it so the fields can be seen."""
    site = SiteSettings.load()
    if to not in dict(destinations(campaign.channel, actor, site)):
        raise NotAllowed("A test goes only to you or to someone on the test list.")
    if not campaign.body.strip():
        raise NotAllowed("There is no message yet.")
    first = audience_contacts(campaign.audience).exclude(first_name="").order_by("pk").first()
    values = _values(first) if first else SAMPLE
    activity.log("campaign.test", actor=actor, obj=campaign)
    return send.queue(
        campaign.channel,
        Message.Category.TEST,
        to,
        f"test:{uuid.uuid4()}",
        marketing.body_for(campaign.channel, campaign.body, values, site),
        subject=render_subject(campaign.subject, values),
        from_address=site.sms_from_marketing if campaign.channel == Channel.SMS else "",
    )


# What happened


def progress(campaign):
    """{recipient status: count}, and why any were left out."""
    rows = campaign.recipients.all()
    statuses = dict(rows.values_list("status").annotate(n=Count("pk")))
    skipped = Counter(
        rows.filter(status=Recipient.Status.SKIPPED).values_list("skip_reason", flat=True)
    )
    return statuses, dict(skipped)


def settled(sender, message, **kwargs):
    """signals.settled receiver: the person's row follows their message."""
    if not message.campaign_id:
        return
    if message.status == Message.Status.BLOCKED:
        change = {"status": Recipient.Status.SKIPPED, "skip_reason": message.reason}
    elif message.status in Recipient.Status.values:
        change = {"status": message.status}
    else:
        return
    Recipient.objects.filter(message_id=message.pk).update(**change)


def replied(sender, inbound, **kwargs):
    """signals.replied receiver: an answer to an offer. A STOP is not one."""
    if inbound.keyword not in ("", InboundMessage.Keyword.YES) or not inbound.reply_to_id:
        return
    Recipient.objects.filter(message_id=inbound.reply_to_id, replied_at=None).update(
        replied_at=inbound.received_at
    )


def withdrawn(sender, suppression, **kwargs):
    """consent.signals.withdrawn receiver: an opt-out soon after an offer counts against it."""
    if suppression.reason == Suppression.Reason.HARD_BOUNCE:
        return  # a dead mailbox is a bounce, not a person asking to stop
    Recipient.objects.filter(
        campaign__channel=suppression.channel,
        address=suppression.address,
        opted_out_at=None,
        message__sent_at__gte=timezone.now() - ATTRIBUTED,
    ).update(opted_out_at=timezone.now())
