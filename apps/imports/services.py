"""The work of the import screens and jobs."""

from . import read
from .models import ImportBatch


def sheet_rows(batch):
    """The rows of the sheet this import uses."""
    return read.read(batch.read_file(), batch.file.name, batch.mapping_used.get("sheet", 0))


def read_upload(batch):
    """First look at the file: that it can be read, its first filled sheet and its headings."""
    data = batch.read_file()
    for sheet in range(len(read.sheet_names(data, batch.file.name))):
        if rows := read.read(data, batch.file.name, sheet):
            break
    else:
        raise read.Unreadable("The file is empty.")
    header = read.guess_header(rows)
    ImportBatch.objects.filter(pk=batch.pk, status=ImportBatch.Status.UPLOADED).update(
        mapping_used={"sheet": sheet, "header_row": header + 1},
        counts={"rows": read.filled_below(rows, header)},
    )
