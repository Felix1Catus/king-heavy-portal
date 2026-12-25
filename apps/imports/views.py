"""The import pages, routed by ImportBatchAdmin."""

import hashlib

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.http import urlencode
from django.views.generic import FormView, TemplateView
from unfold.views import UnfoldModelAdminViewMixin

from apps.core import activity, jobs

from . import mapping, read, services, tasks
from .forms import MappingForm, SheetForm, UploadForm
from .models import ImportBatch
from .preview import FLAGS, OUTCOMES

Status = ImportBatch.Status
WORKING = (Status.MAPPED, Status.PREVIEWING, Status.COMMITTING)
BUSY = "This import is being worked on or has been imported. Nothing was changed."
ROWS_A_PAGE = 50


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

    def step(self, batch):
        """Which part of the page is shown."""
        read_once = bool(batch.file) and "header_row" in batch.mapping_used
        if batch.status in WORKING or (batch.status == Status.UPLOADED and not read_once):
            return "working"
        if read_once and batch.status in services.EDITABLE:
            asked = self.request.method == "POST" or self.request.GET.get("step") == "map"
            if batch.status != Status.READY or asked:
                return "map"
        return batch.status  # ready, done, or failed with nothing left to do

    def get_context_data(self, **kwargs):
        batch = kwargs.pop("batch", None) or self.batch()
        step = self.step(batch)
        context = super().get_context_data(batch=batch, step=step, **kwargs)
        if step in (Status.READY, Status.DONE):
            context |= self.rows_context(batch)
        if step != "map":
            return context
        try:
            data = batch.read_file()
            sheets = read.sheet_names(data, batch.file.name)
            context["sheet_form"] = SheetForm(sheets=sheets, initial=batch.mapping_used)
            sheet = services.load_sheet(batch)
        except read.Unreadable as error:
            context["problem"] = str(error)
            return context
        context["sheet"] = sheet
        if "form" not in context:
            columns, rules = services.saved_mapping(sheet)
            context["form"] = MappingForm(sheet=sheet, initial=self.initial(columns, rules))
        return context

    def rows_context(self, batch):
        """The counts, and one page of the rows, all or those with one outcome or flag."""
        rows = batch.rows.all()
        outcome, flag = self.request.GET.get("outcome"), self.request.GET.get("flag")
        if outcome in OUTCOMES:
            rows = rows.filter(outcome=outcome)
        if flag in FLAGS:
            rows = rows.filter(flags__contains=[flag])
        page = Paginator(rows, ROWS_A_PAGE).get_page(self.request.GET.get("p"))
        for row in page:
            row.outcome_label = OUTCOMES.get(row.outcome, "")
            row.flag_labels = [FLAGS[name] for name in row.flags]
        counts, flags = batch.counts, batch.counts.get("flags", {})
        chosen = [("outcome", outcome)] if outcome in OUTCOMES else []
        chosen += [("flag", flag)] if flag in FLAGS else []
        return {
            "page": page,
            "outcomes": [(key, label, counts.get(key, 0)) for key, label in OUTCOMES.items()],
            "flags": [(key, label, flags.get(key, 0)) for key, label in FLAGS.items()],
            "chosen": urlencode(chosen),
        }

    @staticmethod
    def initial(columns, rules):
        initial = {f"column_{index}": target for index, target in enumerate(columns)}
        initial["rule_all"] = rules.get("all", False)
        initial["rule_column"] = rules.get("column", "")
        initial["rule_values"] = rules.get("values", [])
        return initial

    def post(self, request, *args, **kwargs):
        batch = self.batch()
        here = redirect("admin:imports_importbatch_change", batch.pk)
        if batch.status not in services.EDITABLE or not batch.file:
            messages.error(request, BUSY)
            return here
        if request.POST.get("action") == "reread":
            self.reread(batch)
            return here
        try:
            sheet = services.load_sheet(batch)
        except (read.Unreadable, KeyError):
            return here  # the page says why
        if request.POST.get("headings") != sheet.signature:
            messages.error(request, "The headings are not the ones shown. Check the columns again.")
            return here
        if request.POST.get("action") == "values":
            return self.render_to_response(
                self.get_context_data(batch=batch, form=self.values_form(sheet))
            )
        columns, _ = services.saved_mapping(sheet)
        form = MappingForm(request.POST, sheet=sheet, initial=self.initial(columns, {}))
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(batch=batch, form=form))
        data = form.cleaned_data
        if not services.start_preview(batch, sheet, data["columns"], data["rules"]):
            messages.error(request, BUSY)
        return here

    def values_form(self, sheet):
        """The same page again, now listing the values of the chosen rule column."""
        posted = self.request.POST
        columns = [
            posted.get(f"column_{index}", mapping.IGNORE) for index in range(len(sheet.names))
        ]
        column = posted.get("rule_column", "")
        _, saved = services.saved_mapping(sheet)
        ticked = posted.getlist("rule_values") or (
            saved.get("values", []) if saved.get("column") == column else []
        )
        rules = {"column": column, "values": ticked, "all": bool(posted.get("rule_all"))}
        return MappingForm(sheet=sheet, initial=self.initial(columns, rules))

    def reread(self, batch):
        """Another sheet or heading row."""
        try:
            sheets = read.sheet_names(batch.read_file(), batch.file.name)
        except read.Unreadable:
            return
        form = SheetForm(self.request.POST, sheets=sheets)
        if not form.is_valid():
            messages.error(self.request, "Choose a row from 1 to 20.")
            return
        services.change_sheet(batch, form.cleaned_data["sheet"], form.cleaned_data["header_row"])
