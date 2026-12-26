"""Import jobs (backend.md section 8). No automatic retry: a person starts them again."""

from procrastinate.contrib.django import app

from apps.accounts.models import User

from . import commit, preview, read, services
from .models import ImportBatch
from .towbook import pull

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


# One upload at a time, so that the others do not hold worker threads waiting for read.turn.
@app.task(name="imports.read_upload", lock="read", pass_context=True)
def read_upload(context, batch_id):
    batch = ImportBatch.objects.filter(pk=batch_id, status=ImportBatch.Status.UPLOADED).first()
    if batch:
        _run(context, batch, services.read_upload)


# One read from Towbook at a time, which also leaves the other worker threads free.
@app.task(name="imports.pull_towbook", lock="towbook", pass_context=True)
def pull_towbook(context, batch_id):
    batch = ImportBatch.objects.filter(pk=batch_id, status=ImportBatch.Status.UPLOADED).first()
    if not batch:
        pull.forget(batch_id)
        return
    if context.job.attempts >= MAX_ATTEMPTS:
        pull.forget(batch_id)
    _run(context, batch, pull.run)


# The lock: one import at a time works out or writes its rows.
@app.task(name="imports.preview_import", lock="import", pass_context=True)
def preview_import(context, batch_id):
    batch = ImportBatch.objects.filter(pk=batch_id).first()
    if batch:
        _run(context, batch, preview.preview)


@app.task(name="imports.commit_import", lock="import", pass_context=True)
def commit_import(context, batch_id, actor_id):
    batch = ImportBatch.objects.filter(pk=batch_id).first()
    if batch:
        actor = User.objects.filter(pk=actor_id).first()
        # After a failure it can be started again: rows already written are skipped.
        _run(
            context,
            batch,
            lambda batch: commit.commit(batch, actor),
            then=ImportBatch.Status.READY,
        )


# 08:00 UTC is the night in Jacksonville. The lock keeps it off an import that is being written.
@app.periodic(cron="0 8 * * *")
@app.task(name="imports.purge", lock="import", queueing_lock="imports_purge")
def purge(timestamp: int):
    services.purge()


# No lock: a sign-in whose read never ran is erased even while an import is being written.
@app.periodic(cron="*/10 * * * *")
@app.task(name="imports.forget_towbook_sessions", queueing_lock="imports_forget_towbook")
def forget_towbook_sessions(timestamp: int):
    pull.forget_old()
