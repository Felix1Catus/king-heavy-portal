"""What each channel cost and what it brought back.

Leads are counted by the day they arrived and spend by the day it was paid, both within the
period, so money from a rental shows against the period its lead came in.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from apps.core.models import SiteSettings

from .google_ads import TEST_FLAG
from .models import Lead, Spend, business_today

CLICK_IDS = ("gclid", "gbraid", "wbraid")
PERIODS = {"30": "Last 30 days", "90": "Last 90 days", "365": "Last 12 months", "all": "All time"}
_COUNTS = ("leads", "responded", "quoted", "converted", "pending", "inquiring", "lost", "no_amount")


def channel_of(source, tracking):
    """An advert click that ended in the chat belongs to the advert, not to the website."""
    if source == Lead.Source.GOOGLE_ADS_FORM or any(tracking.get(key) for key in CLICK_IDS):
        return Spend.Channel.GOOGLE_ADS
    if source == Lead.Source.MESSENGER or tracking.get("fbclid"):
        return Spend.Channel.FACEBOOK
    if str(tracking.get("utm_medium", "")).lower() in ("sms", "email"):
        return Spend.Channel.CAMPAIGNS
    if source in (Lead.Source.CHAT, Lead.Source.WEBSITE_FORM):
        return Spend.Channel.WEBSITE
    if source == Lead.Source.PHONE:
        return Spend.Channel.PHONE
    return Spend.Channel.OTHER


def _empty(title):
    row = {"title": title, "spend": Decimal(0), "back": Decimal(0)}
    return row | dict.fromkeys(_COUNTS, 0)


def _ratios(row):
    """A ratio with nothing underneath it is left blank, not shown as zero."""
    row["rate"] = round(100 * row["converted"] / row["leads"]) if row["leads"] else None
    row["per_dollar"] = row["back"] / row["spend"] if row["spend"] else None
    paid = row["spend"] and row["converted"]
    row["cost_each"] = row["spend"] / row["converted"] if paid else None
    return row


def report(period):
    """(rows by channel, total) for one of PERIODS."""
    today = business_today()
    leads = Lead.objects.exclude(tracking__has_key=TEST_FLAG)
    spend = Spend.objects.filter(spent_on__lte=today)
    if period != "all":
        zone = ZoneInfo(SiteSettings.load().business_tz)
        first = today - timedelta(days=int(period) - 1)
        leads = leads.filter(created_at__gte=datetime.combine(first, time.min, zone))
        spend = spend.filter(spent_on__gte=first)

    rows = {channel: _empty(channel.label) for channel in Spend.Channel}
    total = _empty("Total")
    for channel, amount in spend.values_list("channel", "amount"):
        for row in (rows[channel], total):
            row["spend"] += amount
    fields = ("source", "tracking", "status", "first_contacted_at", "rental_amount")
    for source, tracking, status, reached, amount in leads.values_list(*fields).iterator():
        for row in (rows[channel_of(source, tracking or {})], total):
            row["leads"] += 1
            row["responded"] += reached is not None
            if status == Lead.Status.CONVERTED:
                row["converted"] += 1
                row["back"] += amount or 0
                row["no_amount"] += amount is None
            elif status in (
                Lead.Status.QUOTED,
                Lead.Status.PENDING,
                Lead.Status.INQUIRING,
                Lead.Status.LOST,
            ):
                row[status] += 1
    used = [_ratios(row) for row in rows.values() if row["leads"] or row["spend"]]
    return used, _ratios(total)
