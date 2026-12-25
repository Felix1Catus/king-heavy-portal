"""Which contact a row is about, and what it would add or contradict (backend.md section 6).

The preview and the commit both go by these, so that they agree.
"""

from apps.contacts.models import ContactMethod

NAMES = ("first_name", "last_name", "company")
FILLED_IF_EMPTY = (*NAMES, "notes")


def addresses(parsed):
    """(kind, value) of a row, phones first: the order in which contacts are looked for."""
    return [
        *((ContactMethod.Kind.PHONE, item["value"]) for item in parsed.get("phones", [])),
        *((ContactMethod.Kind.EMAIL, item["value"]) for item in parsed.get("emails", [])),
    ]


def owners(wanted):
    """{(kind, value): contact id} for those already on a contact; a merged one's keeper."""
    found = {}
    for kind in ContactMethod.Kind.values:
        values = sorted({value for k, value in wanted if k == kind})
        for start in range(0, len(values), 5000):
            rows = ContactMethod.objects.filter(
                kind=kind, value__in=values[start : start + 5000]
            ).values_list("value", "contact_id", "contact__merged_into_id")
            found.update({(kind, value): keeper or own for value, own, keeper in rows})
    return found


def differences(contact, parsed):
    """Names the row gives differently: the contact's stay, and a person decides."""
    return [
        {"field": field, "current": getattr(contact, field), "imported": parsed[field]}
        for field in NAMES
        if parsed[field]
        and getattr(contact, field)
        and " ".join(parsed[field].casefold().split())
        != " ".join(getattr(contact, field).casefold().split())
    ]


def to_fill(contact, parsed):
    """The empty fields of the contact that the row can fill."""
    return {
        field: parsed[field]
        for field in FILLED_IF_EMPTY
        if parsed[field] and not getattr(contact, field)
    }
