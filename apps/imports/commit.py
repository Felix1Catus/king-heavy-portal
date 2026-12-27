"""The commit job: write the previewed rows into contacts (backend.md section 6, step 7).

No consent is written from a file. Contacts are matched again as each row is written, only empty
fields are filled, and a number or email is added only if no contact holds it. One added to a
"Do not contact" person is opted out by contacts.services, as any other would be.
"""

from auditlog.context import set_actor
from django.db import transaction
from django.utils import timezone

from apps.contacts.models import Contact
from apps.contacts.services import add_method, locked
from apps.core import activity

from . import match
from .models import ImportBatch, ImportRow
from .preview import counted
from .services import Status
from .towbook.customers import one_kind

ROWS_A_TRANSACTION = 500


def _write(batch, row, actor, seen):
    """Put one row into a contact. `seen` holds the contacts earlier rows of this file went to."""
    wanted = match.addresses(row.parsed)
    owners = match.owners(wanted)
    ids = list(dict.fromkeys(owners[address] for address in wanted if address in owners))
    row.flags = [flag for flag in row.flags if flag != "conflict"]
    row.conflicts = []
    if not wanted or len(ids) > 1:
        row.outcome = "held"
        if ids:
            row.flags.append("conflict")
            row.conflicts = [{"field": "contacts", "ids": ids}]
    else:
        if ids:
            contact = locked(ids[0])
            row.conflicts = match.differences(contact, row.parsed)
            if row.conflicts:
                row.flags.append("conflict")
        else:
            contact = Contact(source=batch.source, source_batch=batch)
        fill = match.to_fill(contact, row.parsed)
        for field, value in fill.items():
            setattr(contact, field, value)
        if not ids:
            contact.save()
        elif fill:
            contact.save(update_fields=[*fill, "updated_at"])

        kinds = {"phone": row.parsed["phones"], "email": row.parsed["emails"]}
        added = [
            add_method(contact, kind, item["typed"], actor)
            for kind, items in kinds.items()
            for item in items
            if (kind, item["value"]) not in owners
        ]
        had = set(contact.tags.values_list("name", flat=True))
        wanted_tags = one_kind(had | set(row.parsed["tags"]))
        tags, outdone = wanted_tags - had, had - wanted_tags
        if tags:
            contact.tags.add(*sorted(tags))
        if outdone:
            contact.tags.remove(*sorted(outdone))

        if not ids:
            row.outcome = "new"
        elif (fill or added or tags) and contact.pk not in seen:
            row.outcome = "update"
        else:
            row.outcome = "duplicate"
        row.contact = contact
        seen.add(contact.pk)
    row.save(update_fields=["outcome", "flags", "conflicts", "contact"])


def commit(batch, actor):
    """Safe to run again after a stop: rows already written are skipped."""
    if not ImportBatch.objects.filter(pk=batch.pk, status=Status.COMMITTING).exists():
        return
    waiting = batch.rows.exclude(outcome="excluded").filter(contact=None)
    waiting = list(waiting.order_by("row_number").values_list("pk", flat=True))
    seen = set(batch.rows.exclude(contact=None).values_list("contact_id", flat=True))
    with set_actor(actor):  # the audit log names who imported
        for start in range(0, len(waiting), ROWS_A_TRANSACTION):
            with transaction.atomic():
                chunk = ImportRow.objects.filter(pk__in=waiting[start : start + ROWS_A_TRANSACTION])
                for row in chunk.order_by("row_number"):
                    _write(batch, row, actor, seen)
    with transaction.atomic():
        counts = counted(list(batch.rows.only("outcome", "flags")))
        ImportBatch.objects.filter(pk=batch.pk).update(
            status=Status.DONE, committed_at=timezone.now(), counts=counts, error=""
        )
        activity.log("import.committed", actor=actor, obj=batch, **counts)
