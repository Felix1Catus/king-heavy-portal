"""The only writer of consent and suppression rows (backend.md section 5).

Every write holds the address lock until its transaction ends. The send gate (task B11) takes the
same lock, so that an opt-out and a send to one address never cross.

Not here yet, because the tables are not: blocking queued messages when somebody opts out (task
B11) and stamping campaign recipients (task D6).
"""

from dataclasses import dataclass
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from apps.contacts.models import Contact, ContactMethod
from apps.core import activity, jobs, normalize
from apps.core.models import Channel, SiteSettings

from .models import ConsentEvent, ConsentState, ConsentText, Purpose, Suppression

Action = ConsentEvent.Action
Source = ConsentEvent.Source
Status = ConsentState.Status
Scope = Suppression.Scope
Reason = Suppression.Reason

PURPOSES = {Channel.SMS: (Purpose.QUOTE, Purpose.MARKETING), Channel.EMAIL: (Purpose.MARKETING,)}
PENDING_FOR = timedelta(days=30)
RESEND_AFTER = timedelta(hours=24)
# Where a ticked or unticked box can come from.
ASKED_IN = (Source.CHAT, Source.WEBSITE_FORM, Source.SIGNUP_PAGE, Source.STAFF, Source.PAPER)
SMS_STOPS = (Reason.SMS_STOP, Reason.SMS_21610)
_ONLY_ON = {
    Reason.SMS_STOP: Channel.SMS,
    Reason.SMS_21610: Channel.SMS,
    Reason.EMAIL_UNSUBSCRIBE: Channel.EMAIL,
    Reason.HARD_BOUNCE: Channel.EMAIL,
    Reason.COMPLAINT: Channel.EMAIL,
}
# What may lift each opt-out. START or UNSTOP is a text reply; a fresh email confirmation comes by
# email; an Admin with a reason does the rest; nothing lifts a complaint.
LIFTED_BY = {
    Reason.SMS_STOP: (Source.SMS_REPLY,),
    Reason.SMS_21610: (Source.SMS_REPLY,),
    Reason.EMAIL_UNSUBSCRIBE: (Source.EMAIL_LINK,),
    Reason.HARD_BOUNCE: (Source.STAFF,),
    Reason.MANUAL: (Source.STAFF,),
    Reason.DO_NOT_CONTACT: (Source.STAFF,),
    Reason.COMPLAINT: (),
}


class CannotLift(Exception):
    pass


@dataclass(frozen=True)
class Requested:
    event: ConsentEvent
    tell_start: bool = False  # a STOP stands: tell the visitor to text START


def lock_address(channel, address):
    """Held until the transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"{channel}:{address}"]
        )


def _normalised(channel, address):
    """The address as stored, or None."""
    if channel == Channel.SMS:
        number = normalize.phone(address)
        return number.e164 if number else None
    if channel == Channel.EMAIL:
        return normalize.email(address)
    raise ValueError(f"unknown channel {channel!r}")


def offers_sms_available():
    """Offers by text are shown and confirmed only once their texting registration is set up."""
    site = SiteSettings.load()
    return bool(site.marketing_sms_enabled and site.twilio_service_marketing)


def _event(channel, address, purpose, action, source, *, contact=None, **fields):
    if contact is None:
        kind = ContactMethod.Kind.PHONE if channel == Channel.SMS else ContactMethod.Kind.EMAIL
        owner = ContactMethod.objects.filter(kind=kind, value=address).values_list("contact_id")
        fields["contact_id"] = next((row[0] for row in owner), None)
    else:
        fields["contact_id"] = contact.pk
    return ConsentEvent.objects.create(
        channel=channel,
        address=address,
        purpose=purpose,
        action=action,
        source=source,
        **fields,
    )


def _state(channel, address, purpose):
    key = {"channel": channel, "address": address, "purpose": purpose}
    ConsentState.objects.get_or_create(**key)
    return ConsentState.objects.select_for_update().get(**key)


def _published(key, version):
    try:
        number = int(version)
    except (TypeError, ValueError):
        return None
    return ConsentText.objects.filter(key=key, version=number, published_at__isnull=False).first()


@transaction.atomic
def request(
    channel,
    address,
    purpose,
    source,
    text,
    box_checked,
    ip=None,
    user_agent="",
    page_url="",
    chat_session=None,
    *,
    contact=None,
    actor=None,
    evidence=None,
):
    """Record a consent box as it was shown: `text` is its wording as (key, version).

    An unticked box changes nothing else, nor does a wording version the portal does not know, nor
    any tick while an opt-out from everything stands. A ticked quote box consents. A ticked offers
    box waits for the person to confirm it from that phone or mailbox.
    """
    address_stored = _normalised(channel, address)
    if address_stored is None:
        raise ValueError("not a phone number or email address")
    address = address_stored
    key, version = text
    if ConsentText.COVERS[key] != (channel, purpose):
        raise ValueError(f"the wording {key} is not for {channel} {purpose}")
    if source not in ASKED_IN:
        raise ValueError(f"no box is shown by {source!r}")
    wording = _published(key, version)
    evidence = dict(evidence or {})
    if wording is None:
        evidence["unknown_wording"] = {"key": key, "version": str(version)[:20]}

    lock_address(channel, address)
    event = _event(
        channel,
        address,
        purpose,
        Action.REQUESTED,
        source,
        contact=contact,
        actor=actor,
        text=wording,
        box_checked=bool(box_checked),
        ip=ip,
        user_agent=(user_agent or "")[:500],
        page_url=(page_url or "")[:2000],
        chat_session_id=getattr(chat_session, "pk", chat_session),
        evidence=evidence,
    )
    stops = set(
        Suppression.objects.active(channel, address)
        .filter(scope=Scope.ALL)
        .values_list("reason", flat=True)
    )
    if not box_checked:
        return Requested(event)
    if stops:
        return Requested(event, tell_start=bool(stops.intersection(SMS_STOPS)))
    if wording is None:
        return Requested(event)
    if purpose == Purpose.MARKETING and channel == Channel.SMS and not offers_sms_available():
        return Requested(event)

    state = _state(channel, address, purpose)
    now = timezone.now()
    if purpose == Purpose.QUOTE:
        state.status = Status.CONFIRMED
        state.last_event = event
        state.save()
        return Requested(event)
    waiting = state.status == Status.PENDING and state.pending_expires_at > now
    just_asked = state.confirm_sent_at is not None and now - state.confirm_sent_at < RESEND_AFTER
    if state.status == Status.CONFIRMED or waiting or just_asked:
        return Requested(event)
    state.status = Status.PENDING
    state.pending_expires_at = now + PENDING_FOR
    state.confirm_sent_at = None
    state.last_event = event
    state.save()
    from .tasks import send_confirmation  # the task calls back into this module

    jobs.defer(send_confirmation, event_id=event.pk)
    return Requested(event)


@transaction.atomic
def confirmation_failed(event_id):
    """The confirmation for this tick could not go: forget the wait, so a later tick tries again."""
    event = ConsentEvent.objects.get(pk=event_id)
    lock_address(event.channel, event.address)
    ConsentState.objects.filter(
        channel=event.channel,
        address=event.address,
        purpose=event.purpose,
        status=Status.PENDING,
        last_event=event,
    ).update(
        status=Status.NONE,
        pending_expires_at=None,
        confirm_sent_at=None,
        updated_at=timezone.now(),
    )


@transaction.atomic
def withdraw(
    channel,
    address,
    reason,
    scope,
    source,
    actor=None,
    inbound=None,
    *,
    contact=None,
    detail="",
):
    """Opt an address out. Returns the standing Suppression.

    An address that does not normalise is still recorded as it came: losing an opt-out is worse
    than keeping an odd one.
    """
    reason, scope = Reason(reason), Scope(scope)
    if _ONLY_ON.get(reason, channel) != channel:
        raise ValueError(f"{reason} does not apply to {channel}")
    address = _normalised(channel, address) or str(address).strip().casefold()

    lock_address(channel, address)
    suppression = (
        Suppression.objects.active(channel, address)
        .filter(reason=reason)
        .select_for_update()
        .first()
    )
    if suppression is None:
        suppression = Suppression.objects.create(
            channel=channel,
            address=address,
            reason=reason,
            scope=scope,
            detail=detail[:500],
            created_by=actor,
        )
    elif scope == Scope.ALL and suppression.scope != Scope.ALL:
        suppression.scope = Scope.ALL
        suppression.save(update_fields=["scope"])

    for purpose in PURPOSES[channel] if scope == Scope.ALL else (Purpose.MARKETING,):
        event = _event(
            channel,
            address,
            purpose,
            Action.WITHDRAWN,
            source,
            contact=contact,
            actor=actor,
            inbound_id=getattr(inbound, "pk", inbound),
            evidence={"reason": reason.value},
        )
        state = _state(channel, address, purpose)
        state.status = Status.WITHDRAWN
        state.pending_expires_at = None
        state.last_event = event
        state.save()
    activity.log(
        "consent.withdrawn",
        actor=actor,
        obj=suppression,
        channel=channel,
        reason=reason.value,
        scope=scope.value,
    )
    return suppression


@transaction.atomic
def lift(suppression, source, actor=None, note="", inbound=None):
    """End one opt-out. It never gives consent back: that takes a new tick or confirmation."""
    lock_address(suppression.channel, suppression.address)
    suppression = Suppression.objects.select_for_update().get(pk=suppression.pk)
    if suppression.lifted_at:
        return suppression
    if source not in LIFTED_BY[suppression.reason]:
        raise CannotLift(f"{suppression.get_reason_display()} cannot be lifted this way.")
    if source == Source.STAFF:
        if actor is None or not actor.has_perm("accounts.manage_settings"):
            raise CannotLift("Only an Admin may lift an opt-out.")
        if not note.strip():
            raise CannotLift("Say why the opt-out is lifted.")
        kind = "phone" if suppression.channel == Channel.SMS else "email"
        if (
            suppression.reason == Reason.DO_NOT_CONTACT
            and Contact.objects.filter(
                methods__kind=kind,
                methods__value=suppression.address,
                do_not_contact_at__isnull=False,
            ).exists()
        ):
            raise CannotLift("Lift Do not contact on the contact itself.")
    suppression.lifted_at = timezone.now()
    suppression.lifted_by = actor
    suppression.lift_reason = note.strip()[:500]
    suppression.save(update_fields=["lifted_at", "lifted_by", "lift_reason"])
    channel = suppression.channel
    for purpose in PURPOSES[channel] if suppression.scope == Scope.ALL else (Purpose.MARKETING,):
        _event(
            channel,
            suppression.address,
            purpose,
            Action.LIFTED,
            source,
            actor=actor,
            inbound_id=getattr(inbound, "pk", inbound),
            evidence={"reason": suppression.reason},
        )
    activity.log(
        "consent.lifted",
        actor=actor,
        obj=suppression,
        channel=channel,
        reason=suppression.reason,
    )
    return suppression


@transaction.atomic
def lift_by_start(address, inbound=None):
    """START or UNSTOP from a phone ends its STOP, and nothing else. YES never comes here."""
    address = _normalised(Channel.SMS, address) or str(address).strip().casefold()
    rows = Suppression.objects.active(Channel.SMS, address).filter(reason__in=SMS_STOPS)
    return [lift(row, Source.SMS_REPLY, inbound=inbound) for row in rows]


class NotPublishable(Exception):
    pass


@transaction.atomic
def publish(wording, actor):
    """Make this version the one that can be shown. It never changes afterwards."""
    wording = ConsentText.objects.select_for_update().get(pk=wording.pk)
    if wording.published_at:
        raise NotPublishable(f"{wording} is already published.")
    if not wording.body.strip():
        raise NotPublishable(f"{wording} has no words.")
    newer = ConsentText.objects.filter(
        key=wording.key, version__gt=wording.version, published_at__isnull=False
    )
    if newer.exists():
        raise NotPublishable(f"A newer version than {wording} is already published.")
    wording.published_at = timezone.now()
    wording.published_by = actor
    wording.save(update_fields=["published_at", "published_by"])
    activity.log(
        "consent_text.published",
        actor=actor,
        obj=wording,
        key=wording.key,
        version=wording.version,
    )
    return wording
