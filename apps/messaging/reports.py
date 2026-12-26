"""What a campaign brought back (task D9): who got it, who answered, and the leads, rentals and
money that followed. Reads only.

The set is the numbers (or addresses) chosen for the campaign, including any left out. A reply is
an answer to that offer that is not a STOP, START, HELP, automatic reply or one staff read as a no.

A lead follows an offer when it arrived within FOLLOWED_WITHIN after the offer reached that
person, matched by their contact, phone or email. One lead counts for one campaign only, the last
offer before it, so that two campaigns never both claim the same rental. It shows what followed,
not what the message caused.
"""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Min, Q
from django.db.models.functions import Coalesce

from apps.contacts.models import ContactMethod
from apps.core.models import Channel, SiteSettings
from apps.leads.google_ads import TEST_FLAG
from apps.leads.models import Lead

from .models import Campaign, InboundMessage, Message, Recipient

FOLLOWED_WITHIN = timedelta(days=30)
# An offer that arrived, or may have: one that failed or bounced brought nobody.
REACHED = (Message.Status.SENT, Message.Status.DELIVERED)
Status = Recipient.Status


def answers(campaign):
    """The replies that count for this campaign, newest first."""
    return InboundMessage.objects.answers().filter(reply_to__campaign=campaign)


def _offers(since):
    return Recipient.objects.filter(message__sent_at__gte=since, message__status__in=REACHED)


def followed(campaigns):
    """{recipient id: [leads]} for the recipients of these campaigns."""
    ids = [c.pk for c in campaigns]
    since = _offers_start(ids)
    if since is None:
        return {}
    # Every campaign's offers since then, not only these: a later one may have the better claim.
    offers = list(
        _offers(since).values_list(
            "pk",
            "campaign_id",
            "contact_id",
            "contact__merged_into_id",
            "address",
            "message__sent_at",
        )
    )
    contacts = {merged or own for _, _, own, merged, _, _ in offers}
    theirs = defaultdict(set)
    for contact, value in ContactMethod.objects.filter(contact_id__in=contacts).values_list(
        "contact_id", "value"
    ):
        theirs[contact].add(value)
    by_key = defaultdict(list)
    for pk, campaign, own, merged, address, sent in offers:
        contact = merged or own
        for key in {("contact", contact), *(("at", v) for v in {address, *theirs[contact]})}:
            by_key[key].append((sent, pk, campaign))

    found = defaultdict(list)
    leads = Lead.objects.filter(created_at__gte=since).exclude(tracking__has_key=TEST_FLAG)
    for lead in leads.order_by("created_at", "pk").iterator():
        keys = [("contact", lead.contact_id), ("at", lead.phone), ("at", lead.email)]
        claims = [
            offer
            for key in keys
            if key[1]
            for offer in by_key.get(key, ())
            if offer[0] <= lead.created_at < offer[0] + FOLLOWED_WITHIN
        ]
        if claims:
            _, recipient, campaign = max(claims)
            if campaign in ids:
                found[recipient].append(lead)
    return found


def _offers_start(ids):
    rows = Recipient.objects.filter(campaign_id__in=ids, message__status__in=REACHED)
    return rows.aggregate(first=Min("message__sent_at"))["first"]


def _money(leads):
    rented = [lead for lead in leads if lead.status == Lead.Status.CONVERTED]
    return {
        "leads": len(leads),
        "rentals": len(rented),
        "money": sum((lead.rental_amount or Decimal(0) for lead in rented), Decimal(0)),
        "no_amount": sum(lead.rental_amount is None for lead in rented),
    }


def _share(part, whole):
    """A percentage, or None when there is nothing to divide by."""
    return round(100 * part / whole) if whole else None


def summary(campaign, leads_of=None):
    """The counts of one campaign. `leads_of` is followed() for it, when already worked out."""
    leads_of = followed([campaign]) if leads_of is None else leads_of
    rows = list(
        Recipient.objects.filter(campaign=campaign).values_list(
            "pk", "status", "message_id", "message__sent_at", "opted_out_at", "message__segments"
        )
    )
    replied_to = set(answers(campaign).values_list("reply_to_id", flat=True))
    count = defaultdict(int)
    leads = []
    for pk, status, message, sent_at, opted_out, parts in rows:
        count[status] += 1
        count["parts"] += parts if sent_at is not None else 0
        count["out"] += sent_at is not None
        count["replied"] += message in replied_to
        count["opted_out"] += opted_out is not None
        leads += leads_of.get(pk, [])
    cost = None
    if campaign.channel == Channel.SMS:  # of what was sent, not of what was booked
        price = SiteSettings.load().sms_segment_cost
        cost = (price * count["parts"]).quantize(Decimal("0.01"))
    return {
        "campaign": campaign,
        "in_set": len(rows),
        "left_out": count[Status.SKIPPED],
        "waiting": count[Status.PENDING] + count[Status.QUEUED],
        "sent": count["out"],
        "delivered": count[Status.DELIVERED],
        "failed": count[Status.FAILED],
        "bounced": count[Status.BOUNCED],
        "unknown": count[Status.UNKNOWN],
        "replied": count["replied"],
        "rate": _share(count["replied"], len(rows)),
        "rate_delivered": _share(count["replied"], count[Status.DELIVERED]),
        "opted_out": count["opted_out"],
        "cost": cost,
        **_money(leads),
    }


def people(campaign, leads_of=None):
    """One entry for each number of the set, for the page and the export."""
    leads_of = followed([campaign]) if leads_of is None else leads_of
    said = {}
    for reply in answers(campaign).order_by("received_at"):
        said.setdefault(reply.reply_to_id, reply)
    rows = Recipient.objects.filter(campaign=campaign).select_related("contact", "message")
    return [
        {
            "recipient": row,
            "reply": said.get(row.message_id) if row.message_id else None,
            "sent": row.message.sent_at if row.message else None,
            **_money(leads_of.get(row.pk, [])),
        }
        for row in rows.order_by("pk")
    ]


def overview(campaigns):
    """(a summary for each, their total): the Money page's table of offers."""
    campaigns = list(campaigns)
    leads_of = followed(campaigns)
    rows = [summary(campaign, leads_of) for campaign in campaigns]
    total = {
        name: sum((row[name] or 0 for row in rows), 0)
        for name in ("sent", "replied", "leads", "rentals", "money", "cost")
    }
    # People, not campaigns: one STOP after two offers counts on both rows and once here.
    stopped = Recipient.objects.filter(campaign__in=campaigns).exclude(opted_out_at=None)
    person = Coalesce("contact__merged_into_id", "contact_id")
    total["opted_out"] = stopped.values_list(person).order_by().distinct().count()
    return rows, total


def started(since=None):
    """Campaigns, newest first. For a period: started in it, or still sending offers in it."""
    rows = Campaign.objects.exclude(started_at=None).order_by("-started_at", "-pk")
    if not since:
        return rows
    in_period = Q(started_at__gte=since) | Q(recipients__message__sent_at__gte=since)
    return rows.filter(pk__in=Campaign.objects.filter(in_period).values("pk"))
