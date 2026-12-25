"""The preview job: what the import would do, one ImportRow per row of the file."""

from django.db import transaction

from . import mapping
from .models import ImportBatch, ImportRow
from .services import Status, load_sheet


def preview(batch):
    waiting = ImportBatch.objects.filter(pk=batch.pk, status__in=(Status.MAPPED, Status.PREVIEWING))
    if not waiting.update(status=Status.PREVIEWING):
        return  # already done, or the mapping is being changed
    batch.refresh_from_db()
    used = batch.mapping_used
    sheet = load_sheet(batch)

    rows, excluded = [], 0
    for number, cells in zip(sheet.numbers, sheet.rows, strict=True):
        row = ImportRow(batch=batch, row_number=number)
        if mapping.is_rental(used["row_rules"], sheet.cells(cells)):
            row.raw = mapping.kept(sheet.names, cells, used["columns"])
        else:
            row.outcome, excluded = "excluded", excluded + 1
        rows.append(row)

    with transaction.atomic():
        batch.rows.all().delete()
        ImportRow.objects.bulk_create(rows, batch_size=500)
        ImportBatch.objects.filter(pk=batch.pk, status=Status.PREVIEWING).update(
            status=Status.READY, counts={"rows": len(rows), "excluded": excluded}
        )
