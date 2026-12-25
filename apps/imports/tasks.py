"""Import jobs (backend.md section 8). No automatic retry: a person starts them again."""

from procrastinate.contrib.django import app

from . import preview, read, services
from .models import ImportBatch

# rescue_stalled gives a dead worker's job to another: a file that keeps killing workers must stop.
MAX_ATTEMPTS = 3


def _run(context, batch, work, *, then=ImportBatch.Status.FAILED):
    """Do `work(batch)`. On failure say why on the import, and leave it at status `then`."""

    def stop(why):
        ImportBatch.objects.filter(pk=batch.pk).update(status=then, error=why)

    if context.job.attempts >= MAX_ATTEMPTS:
        stop("The worker stopped several times on this file.")
        return
    try:
        work(batch)
    except read.Unreadable as error:
        stop(str(error))
    except Exception:
        stop("Something went wrong. An Admin can see why among the failed jobs.")
        raise


@app.task(name="imports.read_upload", pass_context=True)
def read_upload(context, batch_id):
    batch = ImportBatch.objects.filter(pk=batch_id, status=ImportBatch.Status.UPLOADED).first()
    if batch:
        _run(context, batch, services.read_upload)


# The lock: one import at a time works out or writes its rows.
@app.task(name="imports.preview_import", lock="import", pass_context=True)
def preview_import(context, batch_id):
    batch = ImportBatch.objects.filter(pk=batch_id).first()
    if batch:
        _run(context, batch, preview.preview)
