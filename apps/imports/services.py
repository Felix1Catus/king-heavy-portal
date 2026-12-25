"""What the import screens and jobs do, apart from the preview and the commit themselves."""

from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.contacts.services import locked
from apps.core import activity, jobs

from . import mapping, match, read
from .models import ImportBatch, ImportMapping, ImportRow

Status = ImportBatch.Status
# Where the mapping may still be changed.
EDITABLE = (Status.UPLOADED, Status.READY, Status.FAILED)
KEPT_FOR = timedelta(days=30)


@dataclass
class Sheet:
    """What the mapping page shows of the chosen sheet: never its rows (see read.look)."""

    sheets: list  # the names of the workbook's sheets
    names: list  # one per column
    locked: list  # per column: is it never read
    count: int  # filled rows below the headings
    samples: list  # per column, its first values
    suggested: list  # per column, a target
    values: dict  # of the columns the rule may use: heading key -> mapping.values_of

    @property
    def signature(self):
        return read.signature(self.names)


@dataclass
class Rows:
    """The headings of the chosen sheet and the filled rows below them, for the preview."""

    names: list
    locked: list
    numbers: list  # the spreadsheet row number of each row
    rows: list

    def cells(self, row):
        """A row as {heading key: text}, for the row rule."""
        return {name.casefold(): cell for name, cell in zip(self.names, row, strict=True)}


def load_sheet(batch):
    """For a worker: the rows themselves."""
    used = batch.mapping_used
    rows = read.read(batch.read_file(), batch.file.name, used["sheet"])
    return Rows(*read.split(rows, used["header_row"] - 1))


def look(batch, rule_column=""):
    """For the web pages. `rule_column` is one posted just now; saved rules name the others."""
    used = batch.mapping_used
    saved = ImportMapping.objects.values_list("row_rules", flat=True)
    wanted = {rules.get("column") for rules in saved} | {rule_column}
    return Sheet(
        **read.look(
            batch.read_file(),
            batch.file.name,
            used["sheet"],
            used["header_row"] - 1,
            {column for column in wanted if column},
        )
    )


def _header_row(rows):
    """Where an earlier mapping found these same headings, else the guess."""
    for saved in ImportMapping.objects.order_by("-updated_at"):
        index = saved.header_row - 1
        if index < len(rows) and read.signature(read.headings(rows[index])) == saved.signature:
            return index
    return read.guess_header(rows)


def read_upload(batch):
    """A worker's look at the file: the first one, or at what was then chosen on screen."""
    used = batch.mapping_used
    chosen = used.get("reread")
    if chosen is None and "header_row" in used:
        return  # an earlier job has already read what was chosen last
    data = batch.read_file()
    if chosen:
        sheet, header = chosen["sheet"], chosen["header_row"] - 1
        rows = read.read(data, batch.file.name, sheet)
        if header >= len(rows):
            raise read.Unreadable(f"The sheet has no row {header + 1}.")
    else:
        sheet, rows = read.first(data, batch.file.name)
        header = _header_row(rows)
    # Not if another sheet or row was chosen meanwhile: that has a job of its own.
    ImportBatch.objects.filter(pk=batch.pk, status=Status.UPLOADED, mapping_used=used).update(
        mapping_used={"sheet": sheet, "header_row": header + 1},
        counts={"rows": read.filled_below(rows, header)},
    )


def saved_mapping(sheet):
    """What to offer for this sheet: (column targets, row rule)."""
    exact = ImportMapping.objects.filter(signature=sheet.signature).first()
    others = ImportMapping.objects.order_by("-updated_at").values_list("columns", flat=True)
    saved = ([exact.columns] if exact else []) + list(others)
    columns = mapping.initial_columns(sheet.names, sheet.locked, sheet.suggested, saved)
    return columns, exact.row_rules if exact else {}


@transaction.atomic
def change_sheet(batch, sheet, header_row):
    """Another sheet or heading row: a worker reads it first, then the columns are asked again.

    What was read before stays until then, and for good if the choice cannot be read.
    """
    from .tasks import read_upload as read_job  # the task calls back into this package

    chosen = {"sheet": sheet, "header_row": header_row}
    changed = ImportBatch.objects.filter(pk=batch.pk, status__in=EDITABLE).update(
        mapping_used={**batch.mapping_used, "reread": chosen}, status=Status.UPLOADED, error=""
    )
    if changed:
        jobs.defer(read_job, batch_id=batch.pk)


@transaction.atomic
def start_preview(batch, sheet, columns, rules):
    """Save the mapping, for this import and for the next one like it, and queue the preview.

    `columns` is {heading key: target}. False if the import is busy or finished.
    """
    from .tasks import preview_import  # the task calls back into this package

    saved, _ = ImportMapping.objects.update_or_create(
        signature=sheet.signature,
        defaults={
            "name": batch.file_name,
            "header_row": batch.mapping_used["header_row"],
            "columns": columns,
            "row_rules": rules,
        },
    )
    changed = ImportBatch.objects.filter(pk=batch.pk, status__in=EDITABLE).update(
        mapping=saved,
        mapping_used={**batch.mapping_used, "columns": columns, "row_rules": rules},
        status=Status.MAPPED,
        error="",
    )
    if changed:
        jobs.defer(preview_import, batch_id=batch.pk)
    return bool(changed)


@transaction.atomic
def start_commit(batch, actor):
    """Queue the import of a previewed file. False if it is not waiting for that."""
    from .tasks import commit_import

    changed = ImportBatch.objects.filter(pk=batch.pk, status=Status.READY).update(
        status=Status.COMMITTING, error=""
    )
    if changed:
        jobs.defer(commit_import, batch_id=batch.pk, actor_id=actor.pk)
    return bool(changed)


@transaction.atomic
def resolve_conflict(row_id, field, choice, actor):
    """Settle one difference: "use" the file's name, or "keep" the contact's.

    The same difference on other rows for the contact is settled with it. A "contacts" conflict
    (two people behind one row) can only be dismissed; merging them is done on the merge page.
    """
    rows = ImportRow.objects.select_for_update().filter(batch__committed_at__isnull=False)
    row = rows.filter(pk=row_id).first()
    item = row and next((c for c in row.conflicts if c["field"] == field), None)
    if not item:
        return False
    same = [row]
    contact = None
    if field in match.NAMES and row.contact_id:
        contact = locked(row.contact_id)
        if choice == "use":
            setattr(contact, field, item["imported"])
            contact.save(update_fields=[field, "updated_at"])
        alike = {"field": field, "imported": item["imported"]}
        same += list(
            rows.filter(contact_id=row.contact_id, conflicts__contains=[alike]).exclude(pk=row.pk)
        )
    for one in same:
        one.conflicts = [
            c
            for c in one.conflicts
            if (c["field"], c.get("imported")) != (field, item.get("imported"))
        ]
    ImportRow.objects.bulk_update(same, ["conflicts"])
    activity.log(
        "import.conflict_resolved",
        actor=actor,
        obj=contact or row.batch,
        field=field,
        choice=choice,
    )
    return True


def purge(now=None):
    """Remove the file and the cells of every upload older than 30 days. Returns how many."""
    old = ImportBatch.objects.filter(ts__lt=(now or timezone.now()) - KEPT_FOR).exclude(file="")
    purged = 0
    for batch in old:
        batch.file.delete(save=False)  # first: a failure below leaves nothing behind unnoticed
        with transaction.atomic():
            batch.rows.update(raw={}, parsed={}, conflicts=[])
            if batch.status != Status.DONE:
                batch.status = Status.FAILED
                batch.error = "Removed after 30 days. Upload the file again to import it."
            batch.save(update_fields=["file", "status", "error"])
            activity.log("import.purged", obj=batch)
        purged += 1
    return purged
