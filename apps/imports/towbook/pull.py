"""Reading calls from Towbook into an import.

The web request signs in, so the password goes no further than that request. What the background
job gets is Towbook's session, encrypted, and it is erased as soon as the calls have been read.
The result is written as the import's spreadsheet, so the columns, the preview, the duplicates and
the opt-outs are handled exactly as for an uploaded file.
"""

import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.contacts.models import Contact
from apps.core import activity, jobs, secrets
from apps.imports import read
from apps.imports.models import ImportBatch, TowbookPull

from . import client, customers, fake

SESSION_KEPT = timedelta(hours=1)  # for a read that never got to run
PRACTICE_TAG = "Practice data"  # on every made-up person, so that they can be found again


def transport():
    return client.https_transport if settings.PROVIDER_TOWBOOK == "live" else fake.transport


@sensitive_variables()
def start(request, session, date_from, date_to, rentals_only):
    """A new import that a background job fills from Towbook."""
    from apps.imports.tasks import pull_towbook  # the task calls back into this package

    practice = settings.PROVIDER_TOWBOOK != "live"
    with transaction.atomic():
        batch = ImportBatch.objects.create(
            file_name=f"{'PRACTICE ' if practice else ''}Towbook calls {date_from} to {date_to}",
            file_sha256="",
            source=Contact.Source.TOWBOOK,
            uploaded_by=request.user,
        )
        TowbookPull.objects.create(
            batch=batch,
            date_from=date_from,
            date_to=date_to,
            rentals_only=rentals_only,
            practice=practice,
            session=secrets.encrypt(json.dumps(session.cookies)),
        )
        activity.log(
            "import.towbook_started",
            request=request,
            obj=batch,
            date_from=date_from.isoformat(),
            date_to=date_to.isoformat(),
        )
        jobs.defer(pull_towbook, batch_id=batch.pk)
    return batch


def forget(batch_id):
    """Erase the sign-in kept for this import."""
    TowbookPull.objects.filter(batch_id=batch_id).update(session=b"")


def forget_old(now=None):
    """Erase any sign-in whose read never ran."""
    before = (now or timezone.now()) - SESSION_KEPT
    return TowbookPull.objects.filter(batch__ts__lt=before).exclude(session=b"").update(session=b"")


@sensitive_variables("cookies", "session")
def run(batch):
    """For a worker: read the calls, keep the customer lines, hand them to the import."""
    from apps.imports.tasks import read_upload

    pull = TowbookPull.objects.get(batch=batch)
    if batch.file:
        return  # an earlier attempt finished
    if not pull.session:
        raise read.Unreadable("The Towbook sign-in was not kept. Start again from Towbook.")
    try:
        if pull.practice != (settings.PROVIDER_TOWBOOK != "live"):
            raise read.Unreadable("The Towbook setting was changed. Start again from Towbook.")
        cookies = json.loads(secrets.decrypt(pull.session))
        session = client.Session(transport(), cookies)
        calls, read_back_to = client.fetch_calls(
            session, pull.date_from, pull.date_to, keep=customers.slim
        )
    except client.TowbookError as error:
        raise read.Unreadable(str(error)) from None
    finally:
        forget(batch.pk)  # read or not, the sign-in has served

    rows, counts = customers.customers(
        calls, pull.date_from, pull.date_to, rentals_only=pull.rentals_only
    )
    if pull.practice:
        for row in rows:
            row["Tags"] = ", ".join(filter(None, (row["Tags"], PRACTICE_TAG)))
    if read_back_to:
        counts["read_back_to"] = read_back_to.isoformat()
    pull.summary = counts
    pull.save(update_fields=["summary"])
    if not rows:
        raise read.Unreadable(_nothing(calls, counts))

    data = customers.to_csv(rows)
    batch.file.save("towbook.csv", ContentFile(data), save=False)
    with transaction.atomic():
        ImportBatch.objects.filter(pk=batch.pk, status=ImportBatch.Status.UPLOADED).update(
            file=batch.file.name, file_sha256=hashlib.sha256(data).hexdigest()
        )
        activity.log("import.towbook_read", obj=batch, **counts)
        jobs.defer(read_upload, batch_id=batch.pk)


def _nothing(calls, counts):
    """Why there is no one to import."""
    if not calls:
        return "Towbook returned no calls up to that date."
    if counts["no_contact"] and not any(call.get("contacts") for call in calls):
        return (
            "None of the calls carried a contact list, so Towbook's data may have changed. "
            "Nothing was imported."
        )
    parts = [
        f"{counts[key]} {label}"
        for key, label in (
            ("outside_dates", "outside the dates"),
            ("cancelled", "cancelled"),
            ("motor_club", "motor club"),
            ("not_rental", "not heavy-equipment rentals"),
            ("no_contact", "without a phone or email"),
        )
        if counts[key]
    ]
    return f"No customers to import. Of {counts['read']} calls: {', '.join(parts)}."
