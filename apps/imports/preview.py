"""The preview job: what the import would do, one ImportRow per row of the file."""

from collections import Counter
from types import SimpleNamespace

from django.db import transaction

from apps.consent.models import Suppression
from apps.contacts.models import Contact, ContactMethod
from apps.core.models import Channel

from . import mapping, match
from .models import ImportBatch, ImportRow
from .parse import parse
from .services import Status, load_sheet
from .towbook.customers import one_kind
from .towbook.pull import PRACTICE_TAG

OUTCOMES = {
    "new": "New",
    "update": "Update",
    "duplicate": "Duplicate",
    "held": "Held",
    "excluded": "Left out",
}
FLAGS = {
    "invalid_phone": "Bad phone",
    "invalid_email": "Bad email",
    "opted_out": "Opted out",
    "conflict": "Conflict",
}


def _rows(batch):
    """The file's rows with the rentals rule and the mapping applied, not yet judged."""
    used = batch.mapping_used
    sheet = load_sheet(batch)
    never = zip(sheet.names, sheet.locked, strict=True)
    columns = used["columns"] | {name.casefold(): mapping.IGNORE for name, no in never if no}
    # Made-up people are tagged whatever the columns were mapped to.
    pulled = getattr(batch, "towbook", None)
    practice = [PRACTICE_TAG] if pulled and pulled.practice else []
    # Asked for everyone: the tags are what tells a renter from the rest, so they are always read,
    # whatever an earlier file's mapping said about a column of that name.
    if pulled and not pulled.rentals_only:
        columns = columns | {"tags": "tag"}
    for number, cells in zip(sheet.numbers, sheet.rows, strict=True):
        row = ImportRow(batch=batch, row_number=number)
        if mapping.is_rental(used["row_rules"], sheet.cells(cells)):
            row.raw = mapping.kept(sheet.names, cells, columns)
            ordered = {name: row.raw[name] for name in sheet.names if name in row.raw}
            row.parsed, row.flags = parse(ordered, columns)
            row.parsed["tags"] = list(dict.fromkeys(row.parsed["tags"] + practice))
        else:
            row.outcome = "excluded"
        yield row


def _opted_out(wanted):
    """Those of the (kind, value) pairs with an opt-out in force, of any scope."""
    found = set()
    for kind, channel in ((ContactMethod.Kind.PHONE, Channel.SMS),
                          (ContactMethod.Kind.EMAIL, Channel.EMAIL)):  # fmt: skip
        values = sorted({value for k, value in wanted if k == kind})
        for start in range(0, len(values), 5000):
            stopped = Suppression.objects.active().filter(
                channel=channel, address__in=values[start : start + 5000]
            )
            found.update((kind, value) for value in stopped.values_list("address", flat=True))
    return found


def _known(contact):
    """What the preview tracks about a contact, saved or still to be made."""
    return SimpleNamespace(
        pk=contact.pk,
        first_name=contact.first_name,
        last_name=contact.last_name,
        company=contact.company,
        notes=contact.notes,
        tags={tag.name for tag in contact.tags.all()} if contact.pk else set(),
        do_not_contact=bool(contact.pk and contact.do_not_contact_at),
        seen=False,  # on an earlier row of this file
    )


def judge(rows):
    """Give each rental row its outcome and flags, as if the rows were imported in turn.

    Outcomes by precedence: excluded, held (nothing to reach them by, or phone and email belong to
    different people), duplicate (the person of an earlier row, or nothing to add), update, new.
    """
    wanted = [address for row in rows for address in match.addresses(row.parsed)]
    owners, stopped = match.owners(wanted), _opted_out(wanted)
    contacts = Contact.objects.prefetch_related("tags").in_bulk(set(owners.values()))
    by_id = {pk: _known(contact) for pk, contact in contacts.items()}
    book = {address: by_id[pk] for address, pk in owners.items()}  # who holds which address

    for row in rows:
        if row.outcome == "excluded":
            continue
        found = match.addresses(row.parsed)
        if stopped.intersection(found):
            row.flags.append("opted_out")
        people = list({id(book[a]): book[a] for a in found if a in book}.values())
        if not found:
            row.outcome = "held"
            continue
        if len(people) > 1:
            row.outcome = "held"
            row.flags.append("conflict")
            row.conflicts = [{"field": "contacts", "ids": [p.pk for p in people if p.pk]}]
            continue

        if people:
            (person,) = people
            row.conflicts = match.differences(person, row.parsed)
            if row.conflicts:
                row.flags.append("conflict")
            adds = (
                match.to_fill(person, row.parsed)
                or any(address not in book for address in found)
                or one_kind(person.tags | set(row.parsed["tags"])) - person.tags
            )
            row.outcome = "update" if adds and not person.seen else "duplicate"
        else:
            person = _known(Contact())
            row.outcome = "new"
        for field, value in match.to_fill(person, row.parsed).items():
            setattr(person, field, value)
        person.tags = one_kind(person.tags | set(row.parsed["tags"]))
        person.seen = True
        if person.do_not_contact and "opted_out" not in row.flags:
            row.flags.append("opted_out")
        book.update({address: person for address in found})


def counted(rows):
    """What ImportBatch.counts holds: rows, each outcome, and each flag."""
    counts = {"rows": len(rows), "excluded": 0, "new": 0, "update": 0, "duplicate": 0, "held": 0}
    counts |= Counter(row.outcome for row in rows)
    counts["flags"] = dict(Counter(flag for row in rows for flag in row.flags))
    return counts


def preview(batch):
    waiting = ImportBatch.objects.filter(pk=batch.pk, status__in=(Status.MAPPED, Status.PREVIEWING))
    if not waiting.update(status=Status.PREVIEWING):
        return  # already done, or the mapping is being changed
    batch.refresh_from_db()
    rows = list(_rows(batch))
    judge(rows)
    with transaction.atomic():
        batch.rows.all().delete()
        ImportRow.objects.bulk_create(rows, batch_size=500)
        ImportBatch.objects.filter(pk=batch.pk, status=Status.PREVIEWING).update(
            status=Status.READY, counts=counted(rows)
        )
