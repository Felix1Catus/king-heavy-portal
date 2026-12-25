"""Which contact a lead belongs to (backend.md section 2)."""

from apps.contacts.filters import search
from apps.contacts.models import Contact, ContactMethod


def match_contact(phone, email):
    """The id of the contact who has exactly this phone, else this email."""
    for kind, value in ((ContactMethod.Kind.PHONE, phone), (ContactMethod.Kind.EMAIL, email)):
        if value:
            method = ContactMethod.objects.filter(kind=kind, value=value).first()
            if method:
                return method.contact_id
    return None


def near_matches(lead):
    """Other contacts that may be the same customer, for a person to look at and merge."""
    shown = Contact.objects.filter(merged_into=None).exclude(pk=lead.contact_id)
    addresses = [value for value in (lead.phone, lead.email) if value]
    found = list(shown.filter(methods__value__in=addresses).distinct()[:5])
    if len(lead.name.split()) >= 2:  # one name alone matches half the list
        alike = search(shown.exclude(pk__in=[c.pk for c in found]), lead.name)
        found += alike.order_by("pk")[: 5 - len(found)]
    return found
