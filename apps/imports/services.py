"""The work of the import screens and jobs before anything is written to contacts."""

from dataclasses import dataclass

from django.db import transaction

from apps.core import jobs

from . import mapping, read
from .models import ImportBatch, ImportMapping

Status = ImportBatch.Status
# Where the mapping may still be changed.
EDITABLE = (Status.UPLOADED, Status.READY, Status.FAILED)


@dataclass
class Sheet:
    """The headings of the chosen sheet and the filled rows below them."""

    names: list
    numbers: list  # the spreadsheet row number of each row
    rows: list

    @property
    def signature(self):
        return read.signature(self.names)

    def column(self, index):
        return [row[index] for row in self.rows]

    def samples(self, index, number=mapping.SAMPLES):
        return [cell for cell in self.column(index) if cell][:number]

    def cells(self, row):
        """A row as {heading key: text}, for the row rule."""
        return {name.casefold(): cell for name, cell in zip(self.names, row, strict=True)}


def load_sheet(batch):
    used = batch.mapping_used
    rows = read.read(batch.read_file(), batch.file.name, used["sheet"])
    header = used["header_row"] - 1
    if header >= len(rows):
        raise read.Unreadable(f"The sheet has no row {header + 1}.")
    filled = [(number, row) for number, row in enumerate(rows, 1) if number > header + 1]
    filled = [(number, row) for number, row in filled if any(row)]
    return Sheet(
        read.headings(rows[header]), [number for number, _ in filled], [row for _, row in filled]
    )


def _header_row(rows):
    """Where an earlier mapping found these same headings, else the guess."""
    for saved in ImportMapping.objects.order_by("-updated_at"):
        index = saved.header_row - 1
        if index < len(rows) and read.signature(read.headings(rows[index])) == saved.signature:
            return index
    return read.guess_header(rows)


def read_upload(batch):
    """First look at the file: that it can be read, its first filled sheet and its headings."""
    data = batch.read_file()
    for sheet in range(len(read.sheet_names(data, batch.file.name))):
        if rows := read.read(data, batch.file.name, sheet):
            break
    else:
        raise read.Unreadable("The file is empty.")
    header = _header_row(rows)
    ImportBatch.objects.filter(pk=batch.pk, status=Status.UPLOADED).update(
        mapping_used={"sheet": sheet, "header_row": header + 1},
        counts={"rows": read.filled_below(rows, header)},
    )


def saved_mapping(sheet):
    """What to offer for this sheet: (column targets, row rule)."""
    exact = ImportMapping.objects.filter(signature=sheet.signature).first()
    others = ImportMapping.objects.order_by("-updated_at").values_list("columns", flat=True)
    saved = ([exact.columns] if exact else []) + list(others)
    samples = [sheet.samples(index, 50) for index in range(len(sheet.names))]
    columns = mapping.initial_columns(sheet.names, samples, saved)
    return columns, exact.row_rules if exact else {}


def change_sheet(batch, sheet, header_row):
    """Read another sheet or take another row for the headings: the columns are asked again."""
    return ImportBatch.objects.filter(pk=batch.pk, status__in=EDITABLE).update(
        mapping_used={"sheet": sheet, "header_row": header_row},
        status=Status.UPLOADED,
        error="",
    )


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
