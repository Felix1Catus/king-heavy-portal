"""An uploaded spreadsheet, its rows, and the column mappings saved for next time (backend.md 2).

The file and each row's cells are kept 30 days (task A21 removes them).
"""

import uuid
from pathlib import PurePath

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models

from apps.contacts.models import Contact


def upload_path(batch, filename):
    """A name of our own: the uploader's may hold a customer's."""
    return f"imports/{uuid.uuid4().hex}{PurePath(filename).suffix.lower()}"


# Where an uploaded file can come from.
SOURCES = [(s.value, s.label) for s in (Contact.Source.TOWBOOK, Contact.Source.UPLOAD)]


class ImportMapping(models.Model):
    """How the columns of files with one set of headings were last read."""

    name = models.CharField(max_length=200)
    signature = models.CharField(max_length=64, unique=True)  # of the sorted headings
    header_row = models.PositiveIntegerField()
    columns = models.JSONField(default=dict)  # heading -> target
    row_rules = models.JSONField(default=dict)  # which rows are rentals
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class ImportBatch(models.Model):
    class Status(models.TextChoices):
        UPLOADED = "uploaded", "Uploaded"
        MAPPED = "mapped", "Waiting for the preview"
        PREVIEWING = "previewing", "Preparing the preview"
        READY = "ready", "Ready to import"
        COMMITTING = "committing", "Importing"
        DONE = "done", "Imported"
        FAILED = "failed", "Failed"

    file_name = models.CharField("file", max_length=200)
    file_sha256 = models.CharField(max_length=64, db_index=True)
    file = models.FileField(upload_to=upload_path, blank=True)
    source = models.CharField(max_length=12, choices=SOURCES, default=Contact.Source.TOWBOOK)
    mapping = models.ForeignKey(
        ImportMapping, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # What this import uses: sheet, header_row, and once mapped, columns and row_rules. "reread"
    # is a sheet and heading row chosen on screen that a worker has yet to read.
    mapping_used = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=Status, default=Status.UPLOADED)
    counts = models.JSONField(default=dict, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    ts = models.DateTimeField("uploaded", auto_now_add=True)
    committed_at = models.DateTimeField("imported", null=True, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        verbose_name = "import"
        ordering = ["-ts", "-pk"]

    def __str__(self):
        return self.file_name

    def read_file(self):
        with self.file.open("rb") as file:
            return file.read()


class TowbookPull(models.Model):
    """One read of calls straight from Towbook, which becomes its batch's file.

    It holds the signed-in session, encrypted, only until the read has used it. The username and
    password are never stored.
    """

    batch = models.OneToOneField(ImportBatch, on_delete=models.CASCADE, related_name="towbook")
    date_from = models.DateField("calls from")
    date_to = models.DateField("calls to")
    rentals_only = models.BooleanField(default=True)
    practice = models.BooleanField(default=False)  # made-up people, not read from Towbook
    session = models.BinaryField(blank=True, default=b"")
    summary = models.JSONField(default=dict, blank=True)  # counts only, never a person

    class Meta:
        verbose_name = "Towbook read"

    def __str__(self):
        return f"Towbook calls {self.date_from} to {self.date_to}"


class ImportRow(models.Model):
    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="rows")
    row_number = models.PositiveIntegerField()  # as the spreadsheet counts, from 1
    raw = models.JSONField(default=dict, blank=True)  # mapped columns only, by heading
    parsed = models.JSONField(default=dict, blank=True)
    outcome = models.CharField(max_length=10, blank=True)
    flags = ArrayField(models.CharField(max_length=20), default=list, blank=True)
    conflicts = models.JSONField(default=list, blank=True)
    contact = models.ForeignKey(
        Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["batch", "row_number"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "row_number"], name="importrow_number")
        ]
        indexes = [models.Index(fields=["batch", "outcome"], name="importrow_outcome")]

    def __str__(self):
        return f"row {self.row_number} of import {self.batch_id}"
