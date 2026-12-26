"""May this message go now? The rules of backend.md section 3. Reads only; send.py acts on it.

The campaign preview asks the same rules about messages that are not saved, with the facts about
their addresses loaded together (Preloaded), so that its counts are what will happen.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db.models import Q

from apps.accounts.models import User
from apps.consent import services as consent
from apps.consent.models import ConsentEvent, ConsentState, ConsentText, Purpose, Suppression
from apps.contacts.models import ContactMethod
from apps.core import normalize
from apps.core.models import Channel, TestAddress

from . import marketing
from .models import InboundMessage, Message

Category = Message.Category
PAUSE_RECHECK = timedelta(minutes=15)
MONTH = timedelta(days=31)  # the window of the monthly cap
# Statuses of a message that has or may have gone, which is what the visitor caps count.
GONE = ("sending", "sent", "delivered", "failed", "bounced", "unknown")


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Defer:
    until: datetime


@dataclass(frozen=True)
class Block:
    why: str


class Facts:
    """What the database knows about one address."""

    def test_listed(self, channel, address):
        return TestAddress.has(channel, address)

    def scopes(self, channel, address):
        stops = Suppression.objects.active(channel, address)
        return set(stops.values_list("scope", flat=True))

    def confirmed(self, channel, address):
        return ConsentState.objects.filter(
            channel=channel,
            address=address,
            purpose=Purpose.MARKETING,
            status=ConsentState.Status.CONFIRMED,
        ).exists()

    def person_addresses(self, m):
        """Every number or address of the person this message is for, and its own."""
        found = {m.to_address}
        if m.contact:
            own = ContactMethod.objects.filter(
                contact_id=m.contact.merged_into_id or m.contact_id, kind=_kind(m.channel)
            )
            found.update(own.values_list("value", flat=True))
        return found

    def stopped(self, m):
        """Whether any of them asked us to stop: people do not think in numbers."""
        stops = Suppression.objects.filter(
            lifted_at=None, channel=m.channel, address__in=self.person_addresses(m)
        )
        return stops.exclude(reason=Suppression.Reason.HARD_BOUNCE).exists()

    def maybe_no(self, m):
        """Whether any of them wrote words like "no" that staff have not called "not a no"."""
        addresses = self.person_addresses(m)
        return (
            InboundMessage.objects.maybe_no()
            .filter(channel=m.channel)
            .filter(Q(from_address__in=addresses) | Q(reply_to__to_address__in=addresses))
            .exists()
        )

    def offers_claimed(self, m, since):
        """When each offer to this number that went, or may have, was taken for sending."""
        return list(
            _offers(since)
            .filter(to_address=m.to_address)
            .exclude(pk=m.pk)
            .values_list("claimed_at", flat=True)
        )


def _kind(channel):
    return ContactMethod.Kind.PHONE if channel == Channel.SMS else ContactMethod.Kind.EMAIL


def _offers(since):
    return Message.objects.filter(
        category=Category.MARKETING, channel=Channel.SMS, status__in=GONE, claimed_at__gt=since
    )


class Preloaded(Facts):
    """The same facts for many addresses of one channel, read in a few queries. `addresses` holds
    every one of each person asked about."""

    def __init__(self, channel, addresses, now):
        rows = {"channel": channel, "address__in": addresses}
        self._listed = set(TestAddress.objects.filter(**rows).values_list("address", flat=True))
        self._scopes = defaultdict(set)
        stops = Suppression.objects.filter(lifted_at=None, **rows)
        self._stopped = set()
        for address, scope, reason in stops.values_list("address", "scope", "reason"):
            self._scopes[address].add(scope)
            if reason != Suppression.Reason.HARD_BOUNCE:
                self._stopped.add(address)
        said = InboundMessage.objects.maybe_no().filter(
            Q(from_address__in=addresses) | Q(reply_to__to_address__in=addresses), channel=channel
        )
        self._maybe_no = {
            a for pair in said.values_list("from_address", "reply_to__to_address") for a in pair
        }
        self._confirmed = set(
            ConsentState.objects.filter(
                purpose=Purpose.MARKETING, status=ConsentState.Status.CONFIRMED, **rows
            ).values_list("address", flat=True)
        )
        self._claimed = defaultdict(list)
        if channel == Channel.SMS:
            sent = _offers(now - MONTH).filter(to_address__in=addresses)
            for address, when in sent.values_list("to_address", "claimed_at"):
                self._claimed[address].append(when)

        self._people = defaultdict(set)
        own = ContactMethod.objects.filter(kind=_kind(channel), value__in=addresses)
        for contact_id, value in own.values_list("contact_id", "value"):
            self._people[contact_id].add(value)

    def person_addresses(self, m):
        return {m.to_address} | self._people.get(m.contact_id, set())

    def stopped(self, m):
        return not self._stopped.isdisjoint(self.person_addresses(m))

    def maybe_no(self, m):
        return not self._maybe_no.isdisjoint(self.person_addresses(m))

    def test_listed(self, channel, address):
        return address in self._listed

    def scopes(self, channel, address):
        return self._scopes.get(address, set())

    def confirmed(self, channel, address):
        return address in self._confirmed

    def offers_claimed(self, m, since):
        return [when for when in self._claimed.get(m.to_address, []) if when > since]


def check(m, s, now, facts=None):
    """Allow(), Defer(until) or Block(why) for Message `m` under the settings `s`."""
    facts = facts or Facts()
    if m.channel == Channel.SMS and not normalize.textable(m.to_address):
        return Block("not_textable")
    if m.channel == Channel.EMAIL and normalize.email(m.to_address) != m.to_address:
        return Block("bad_address")
    campaign = m.campaign.status if m.campaign_id else ""
    if campaign == "cancelled":
        return Block("cancelled")
    if campaign == "paused" or (s.sending_paused and m.category != Category.STAFF):
        return Defer(now + PAUSE_RECHECK)
    test_mode = s.test_mode or settings.FORCE_TEST_MODE
    if test_mode and not facts.test_listed(m.channel, m.to_address):
        return Block("test_mode")
    scopes = facts.scopes(m.channel, m.to_address)
    if Suppression.Scope.ALL in scopes and m.system_key != "stop_ack":
        return Block("opted_out")
    match m.category:
        case Category.MARKETING:
            return _marketing(m, s, now, scopes, facts)
        case Category.STAFF:
            if m.to_address in (s.sms_from_alerts, s.sms_from_marketing):
                return Block("to_is_sender")
        case Category.TEST:
            if not _may_test(m, s):
                return Block("not_a_test_address")
        case Category.VISITOR:
            return _visitor(m, s, now)
        case Category.CONFIRMATION:
            return _confirmation(m, s, now)
        case _:
            return Block("not_built")
    return Allow()  # no hours or limits for staff


def _visitor(m, s, now):
    """A text needs the quote box ticked in the very chat that causes it. Both kinds are capped."""
    if m.channel == Channel.SMS and not _ticked_in_its_chat(m):
        return Block("no_consent")
    # claimed_at is empty on a message refused before any try, so those do not count.
    went = Message.objects.filter(
        category=Category.VISITOR, channel=m.channel, status__in=GONE
    ).exclude(pk=m.pk)
    return _capped(went, m, s, now)


def _confirmation(m, s, now):
    """The "reply YES", the confirm email, the welcome and the answer to "opt out"."""
    match m.system_key:
        case "stop_ack":  # once for each opt-out: its key sees to that
            return Allow()
        case "sms_confirm" | "email_confirm":
            wanted = ConsentState.Status.PENDING
        case "sms_signed_up":
            wanted = ConsentState.Status.CONFIRMED
        case _:
            return Block("not_built")
    if m.channel == Channel.SMS and not consent.offers_sms_available():
        return Block("sms_not_registered")
    state = ConsentState.objects.filter(
        channel=m.channel, address=m.to_address, purpose=Purpose.MARKETING, status=wanted
    )
    if wanted == ConsentState.Status.PENDING:
        state = state.filter(pending_expires_at__gt=now)
    if not state.exists():
        return Block("no_consent")
    went = Message.objects.filter(
        category=Category.CONFIRMATION, channel=m.channel, status__in=GONE
    ).exclude(system_key="stop_ack")
    return _capped(went.exclude(pk=m.pk), m, s, now)


def _capped(went, m, s, now):
    """The per-address and hourly limits of messages a stranger's typing can cause."""
    to_them = went.filter(to_address=m.to_address, claimed_at__gt=now - timedelta(days=1))
    in_all = went.filter(claimed_at__gt=now - timedelta(hours=1))
    if to_them.count() >= s.visitor_per_address_day or in_all.count() >= s.visitor_per_hour:
        return Block("frequency_cap")
    return Allow()


def _ticked_in_its_chat(m):
    if m.chat_session_id is None:
        return False
    confirmed = ConsentState.objects.filter(
        channel=m.channel,
        address=m.to_address,
        purpose=Purpose.QUOTE,
        status=ConsentState.Status.CONFIRMED,
    )
    ticked = ConsentEvent.objects.filter(
        channel=m.channel,
        address=m.to_address,
        purpose=Purpose.QUOTE,
        action=ConsentEvent.Action.REQUESTED,
        box_checked=True,
        chat_session_id=m.chat_session_id,
        text__key=ConsentText.Key.SMS_QUOTE,
    )
    return confirmed.exists() and ticked.exists()


def _marketing(m, s, now, scopes, facts):
    if scopes:
        return Block("unsubscribed")
    if m.contact and m.contact.do_not_contact_at:
        return Block("do_not_contact")
    if facts.stopped(m):
        return Block("stopped_elsewhere")
    if facts.maybe_no(m):
        return Block("maybe_no")
    if not facts.confirmed(m.channel, m.to_address):
        return Block("no_consent")
    if m.channel == Channel.EMAIL:
        if not (settings.MARKETING_EMAIL_ENABLED and s.legal_name and s.postal_address):
            return Block("email_not_ready")
    else:
        if not (s.marketing_sms_enabled and s.twilio_service_marketing):
            return Block("sms_not_registered")
        if not marketing.says_how_to_stop(m.body):
            return Block("no_footer")
        claimed = facts.offers_claimed(m, now - MONTH)
        today = sum(when > now - timedelta(days=1) for when in claimed)
        if today >= s.marketing_cap_24h or len(claimed) >= s.marketing_cap_30d:
            return Block("frequency_cap")
    when = marketing.next_allowed(m.channel, m.to_address, s, now)
    if when is None:
        return Block("no_hours")
    return Defer(when) if when > now else Allow()


def _may_test(m, s):
    """A test goes to our own people only: the test list, the main number, a user's own."""
    if TestAddress.has(m.channel, m.to_address):
        return True
    if m.channel == Channel.SMS:
        ours = User.objects.filter(is_active=True, mobile=m.to_address).exists()
        return ours or m.to_address == s.alert_main_number
    return User.objects.filter(is_active=True, email__iexact=m.to_address).exists()
