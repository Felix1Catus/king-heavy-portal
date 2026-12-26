"""Offers confirmation (backend.md section 5): one text or email per tick, answered by YES or a
button behind the link. consent.services decides; this writes the words and queues them.
"""

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.urls import reverse

from apps.contacts.models import Contact
from apps.core.models import Channel, SiteSettings
from apps.messaging import send
from apps.messaging.models import Message, Template
from apps.messaging.render import MergeError, render, render_subject

from . import services
from .models import ConsentEvent

SALT = "consent.confirm"
MAX_AGE = 30 * 24 * 3600
PREFIX = services.CONFIRMATION_KEY
# Used when the template has been deleted or cannot be filled in.
BUILT_IN = {
    Template.Key.SMS_CONFIRM: (
        "",
        "King Heavy Equipment: Reply YES to get offers, up to 4 msgs/mo. Msg & data rates may "
        "apply. Reply HELP for help, STOP to cancel.",
    ),
    Template.Key.SMS_SIGNED_UP: (
        "",
        "King Heavy Equipment: You're signed up for offers. Reply STOP to cancel.",
    ),
    Template.Key.EMAIL_CONFIRM: (
        "Please confirm: offers from King Heavy Equipment",
        "You asked for news and offers from King Heavy Equipment. Please confirm your email "
        "address. If you did not ask, ignore this email and you will get nothing more.",
    ),
}


def token(event_id):
    return signing.dumps(event_id, salt=SALT)


def event_for(value):
    """The tick a link was made for, or None when the link is not ours or is too old."""
    try:
        pk = signing.loads(value, salt=SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        return None
    return ConsentEvent.objects.filter(pk=pk, channel=Channel.EMAIL).first()


def _wording(key):
    template = Template.objects.filter(system_key=key).first()
    if template:
        try:
            return render_subject(template.subject, {}), render(template.body, {})
        except MergeError:
            pass
    return BUILT_IN[key]


def _queue(event, key, system_key, subject, body):
    site = SiteSettings.load()
    return send.queue(
        event.channel,
        Message.Category.CONFIRMATION,
        event.address,
        key,
        body,
        subject=subject,
        system_key=system_key,
        contact=Contact.objects.filter(pk=event.contact_id).first(),
        from_address=site.sms_from_marketing if event.channel == Channel.SMS else "",
    )


@transaction.atomic
def send_for(event_id):
    """The confirmation of one tick, once: nothing if the wait is over or it has gone."""
    event = ConsentEvent.objects.filter(pk=event_id).first()
    if event is None or not services.confirmation_sent(event):
        return
    email = event.channel == Channel.EMAIL
    system_key = Template.Key.EMAIL_CONFIRM if email else Template.Key.SMS_CONFIRM
    subject, body = _wording(system_key)
    if email:
        link = settings.PUBLIC_BASE_URL + reverse("consent:confirm", args=[token(event.pk)])
        body = f"{body}\n\nConfirm here: {link}"
    _queue(event, f"{PREFIX}{event.pk}", system_key, subject, body)


def welcome(confirmed):
    """The "you're signed up" text, after a YES."""
    subject, body = _wording(Template.Key.SMS_SIGNED_UP)
    _queue(confirmed, f"signedup:{confirmed.pk}", Template.Key.SMS_SIGNED_UP, subject, body)


def settled(sender, message, **kwargs):
    """A confirmation that could not go ends the wait, so a later tick tries again."""
    status = Message.Status
    if message.category != Message.Category.CONFIRMATION:
        return
    if not message.idempotency_key.startswith(PREFIX):
        return
    if message.status in (status.BLOCKED, status.FAILED, status.BOUNCED):
        services.confirmation_failed(int(message.idempotency_key.removeprefix(PREFIX)))
