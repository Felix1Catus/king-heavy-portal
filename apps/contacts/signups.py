"""Somebody who confirms offers and is not yet a contact becomes one, so that campaigns, which
write to contacts, can reach them. Only a confirmed address does this: what is typed into a public
form and never confirmed adds nobody.
"""

from apps.consent.models import ConsentState, Purpose
from apps.core.models import Channel

from .models import Contact, ContactMethod
from .services import add_method

SOURCES = {
    "signup_page": Contact.Source.SIGNUP_PAGE,
    "chat": Contact.Source.CHAT,
    "website_form": Contact.Source.WEBSITE_FORM,
}
KINDS = {Channel.SMS: ContactMethod.Kind.PHONE, Channel.EMAIL: ContactMethod.Kind.EMAIL}


def confirmed(sender, event, asked, **kwargs):
    """consent.signals.confirmed receiver."""
    kind = KINDS[event.channel]
    if ContactMethod.objects.filter(kind=kind, value=event.address).exists():
        return
    given = asked.evidence
    first = str(given.get("first_name", ""))[:100]
    last = str(given.get("last_name", ""))[:100]
    contact = _same_signup(given.get("other"), first, last) or Contact.objects.create(
        first_name=first,
        last_name=last,
        source=SOURCES.get(asked.source, Contact.Source.MANUAL),
    )
    add_method(contact, kind, event.address)


def _same_signup(other, first, last):
    """The contact made a moment ago by the other half of the same sign-up, once it too is
    confirmed. Never an existing customer: what a stranger types must not change their record."""
    if not other:
        return None
    channel, address = other
    proven = ConsentState.objects.filter(
        channel=channel,
        address=address,
        purpose=Purpose.MARKETING,
        status=ConsentState.Status.CONFIRMED,
    )
    method = (
        ContactMethod.objects.filter(
            kind=KINDS[Channel(channel)],
            value=address,
            contact__source=Contact.Source.SIGNUP_PAGE,
            contact__first_name=first,
            contact__last_name=last,
        )
        .select_related("contact")
        .first()
    )
    return method.contact if method and proven.exists() else None
