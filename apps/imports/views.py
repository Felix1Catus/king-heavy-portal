"""The import pages, routed by ImportBatchAdmin."""

import hashlib

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.utils import timezone
from django.views.generic import FormView, TemplateView
from unfold.views import UnfoldModelAdminViewMixin

from apps.core import activity, jobs

from . import read, services, tasks
from .forms import UploadForm
from .models import ImportBatch


class UploadView(UnfoldModelAdminViewMixin, FormView):
    title = "Upload a spreadsheet"
    permission_required = "accounts.run_import"
    template_name = "admin/imports/upload.html"
    form_class = UploadForm

    @transaction.atomic
    def form_valid(self, form):
        upload = form.cleaned_data["file"]
        digest = hashlib.sha256()
        for chunk in upload.chunks():
            digest.update(chunk)
        earlier = ImportBatch.objects.filter(file_sha256=digest.hexdigest()).first()
        batch = ImportBatch.objects.create(
            file_name=upload.name[:200],
            file_sha256=digest.hexdigest(),
            file=upload,
            source=form.cleaned_data["source"],
            uploaded_by=self.request.user,
        )
        activity.log("import.uploaded", request=self.request, obj=batch)
        jobs.defer(tasks.read_upload, batch_id=batch.pk)
        if earlier:
            when = timezone.localtime(earlier.ts)
            messages.warning(
                self.request, f"This same file was uploaded before, on {when:%Y-%m-%d %H:%M %Z}."
            )
        return redirect("admin:imports_importbatch_change", batch.pk)


class BatchView(UnfoldModelAdminViewMixin, TemplateView):
    """One import: what it shows depends on how far the import has come."""

    title = "Import"
    permission_required = "accounts.run_import"
    template_name = "admin/imports/batch.html"

    def batch(self):
        batch = self.model_admin.get_object(self.request, self.kwargs["pk"])
        if batch is None:
            raise Http404
        return batch

    def get_context_data(self, **kwargs):
        batch = self.batch()
        context = super().get_context_data(batch=batch, **kwargs)
        header = batch.mapping_used.get("header_row")
        # Read by a worker, and not yet being worked on again.
        context["working"] = batch.status == ImportBatch.Status.UPLOADED and not header
        if batch.status == ImportBatch.Status.UPLOADED and header:
            try:
                rows = services.sheet_rows(batch)
            except read.Unreadable as error:
                context["problem"] = str(error)
            else:
                context["headings"] = read.headings(rows[header - 1])
        return context
