"""May this message go now? The rules of backend.md section 3. Reads only; send.py acts on it.

Built so far: the rules for every message, staff alerts, test sends, and the marketing blocks.
Marketing hours and caps (task D4), texts to visitors (C5) and confirmations (B16, D1) are not,
so those are blocked rather than guessed.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings

from apps.accounts.models import User
from apps.consent.models import ConsentState, Purpose, Suppression
from apps.core import normalize
from apps.core.models import Channel, TestAddress

from .models import Message

Category = Message.Category
PAUSE_RECHECK = timedelta(minutes=15)


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Defer:
    until: datetime


@dataclass(frozen=True)
class Block:
    why: str


def check(m, s, now):
    """Allow(), Defer(until) or Block(why) for Message `m` under the settings `s`."""
    if m.channel == Channel.SMS and not normalize.textable(m.to_address):
        return Block("not_textable")
    if m.channel == Channel.EMAIL and normalize.email(m.to_address) != m.to_address:
        return Block("bad_address")
    if s.sending_paused and m.category != Category.STAFF:
        return Defer(now + PAUSE_RECHECK)
    if (s.test_mode or settings.FORCE_TEST_MODE) and not TestAddress.has(m.channel, m.to_address):
        return Block("test_mode")
    stops = Suppression.objects.active(m.channel, m.to_address)
    scopes = set(stops.values_list("scope", flat=True))
    if Suppression.Scope.ALL in scopes and m.system_key != "stop_ack":
        return Block("opted_out")
    match m.category:
        case Category.MARKETING:
            return _marketing(m, s, scopes)
        case Category.STAFF:
            if m.to_address in (s.sms_from_alerts, s.sms_from_marketing):
                return Block("to_is_sender")
        case Category.TEST:
            if not _may_test(m, s):
                return Block("not_a_test_address")
        case _:  # visitor and confirmation: their consent and cap rules come with those tasks
            return Block("not_built")
    return Allow()  # no hours or limits for staff


def _marketing(m, s, scopes):
    if scopes:
        return Block("unsubscribed")
    if m.contact and m.contact.do_not_contact_at:
        return Block("do_not_contact")
    confirmed = ConsentState.objects.filter(
        channel=m.channel,
        address=m.to_address,
        purpose=Purpose.MARKETING,
        status=ConsentState.Status.CONFIRMED,
    )
    if not confirmed.exists():
        return Block("no_consent")
    if m.channel == Channel.EMAIL:
        if not (settings.MARKETING_EMAIL_ENABLED and s.legal_name and s.postal_address):
            return Block("email_not_ready")
        return Allow()
    if not (s.marketing_sms_enabled and s.twilio_service_marketing):
        return Block("sms_not_registered")
    return Block("sms_not_ready")  # until task D4 builds the hours and the caps


def _may_test(m, s):
    """A test goes to our own people only: the test list, the main number or a user's address."""
    if TestAddress.has(m.channel, m.to_address):
        return True
    if m.channel == Channel.SMS:
        return m.to_address == s.alert_main_number
    return User.objects.filter(is_active=True, email__iexact=m.to_address).exists()
