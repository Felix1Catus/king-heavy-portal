"""What every offer must keep to: the hours, how to stop, and the fields it may use
(backend.md section 3). Reads only; the gate and campaigns.py use it.
"""

import re
from datetime import timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import phonenumbers
from phonenumbers import timezone as phone_zones

from apps.core.models import Channel

from .render import check, render

SMS_STOP_LINE = "Reply STOP to opt out."
FIELDS = ("first_name", "name")  # all a campaign knows about a person
_HOW_TO_STOP = re.compile(r"\b(reply|text|send)\s+stop\b", re.IGNORECASE)
_EITHER = ("America/New_York", "America/Chicago")
_LOCAL_HOURS = range(8, 20)  # Florida's law, at the person's own clock


def says_how_to_stop(body):
    return bool(_HOW_TO_STOP.search(body))


def check_fields(text):
    """Raise MergeError unless every field of `text` is one a campaign can fill."""
    check(text)
    for name in re.findall(r"\{([a-z_]+)", text):
        if name not in FIELDS:
            raise ValueError(f"A campaign cannot fill {{{name}}}. Use {{first_name|there}}.")


def body_for(channel, text, values, site):
    """The message one person gets: their fields filled in, and the footer added."""
    body = render(text, values).strip()
    if channel == Channel.SMS:
        return body if says_how_to_stop(body) else f"{body}\n{SMS_STOP_LINE}"
    # The unsubscribe link is Postmark's, added by its adapter.
    footer = [line for line in (site.legal_name, site.postal_address) if line and line not in body]
    return "\n\n".join([body, "\n".join(footer)]) if footer else body


def zones_of(address):
    zones = tuple(phone_zones.time_zones_for_number(phonenumbers.parse(address)))
    return _EITHER if "Etc/Unknown" in zones or len(zones) > 2 else zones


def next_allowed(channel, address, site, now):
    """The first moment from `now` when an offer may reach this address, or None.

    Inside the company's marketing hours on Eastern time, and for a phone also between 8 AM and
    8 PM where its area code is.
    """
    zones = zones_of(address) if channel == Channel.SMS else ()
    return _first(zones, site.business_tz, site.marketing_start, site.marketing_end, now)


@lru_cache(maxsize=256)
def _first(zones, business_tz, start, end, now):
    ours = ZoneInfo(business_tz)
    theirs = [ZoneInfo(zone) for zone in zones]
    moment = now
    for _ in range(7 * 24 * 4):
        if start <= moment.astimezone(ours).time() < end and all(
            moment.astimezone(zone).hour in _LOCAL_HOURS for zone in theirs
        ):
            return moment
        past = timedelta(
            minutes=moment.minute % 15, seconds=moment.second, microseconds=moment.microsecond
        )
        moment = moment - past + timedelta(minutes=15)
    return None
