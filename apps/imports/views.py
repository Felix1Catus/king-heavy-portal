"""The import pages, routed by ImportBatchAdmin."""

import hashlib

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.generic import FormView, TemplateView
from unfold.views import UnfoldModelAdminViewMixin

from apps.contacts.models import Contact
from apps.core import activity, jobs
from apps.core.models import SiteSettings

from . import mapping, match, read, services, tasks
from .forms import MappingForm, SheetForm, UploadForm
from .models import ImportBatch, ImportRow
from .preview import FLAGS, OUTCOMES

Status = ImportBatch.Status
WORKING = (Status.MAPPED, Status.PREVIEWING, Status.COMMITTING)
BUSY = "This import is being worked on or has been imported. Nothing was changed."
ROWS_A_PAGE = 50
MADE_UP = "These people are made up: they can be imported only while the portal is in test mode."


def in_test_mode():
    return settings.FORCE_TEST_MODE or SiteSettings.load().test_mode


class UploadView(UnfoldModelAdminViewMixin, FormView):
    title = "Import contacts"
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
        unread = not read_once or "reread" in batch.mapping_used
        if batch.status in WORKING or (batch.status == Status.UPLOADED and unread):
            return "working"
        if read_once and batch.status in services.EDITABLE:
            asked = self.request.method == "POST" or self.request.GET.get("step") == "map"
            if batch.status != Status.READY or asked:
                return "map"
        return batch.status  # ready, done, or failed with nothing left to do

    def get_context_data(self, **kwargs):
        batch = kwargs.pop("batch", None) or self.batch()
        sheet = kwargs.pop("sheet", None)  # one the request has already had read
        step = "busy" if "kept" in kwargs else self.step(batch)
        context = super().get_context_data(batch=batch, step=step, **kwargs)
        if step in (Status.READY, Status.DONE):
            context |= self.rows_context(batch)
        if step != "map":
            return context
        if sheet is None:
            try:
                sheet = services.look(batch, "rental")  # for row_rules below
            except read.Unreadable as error:
                context["problem"] = str(error)
                return context
        context["sheet_form"] = SheetForm(sheets=sheet.sheets, initial=batch.mapping_used)
        context["sheet"] = sheet
        if "form" not in context:
            columns, rules = services.saved_mapping(sheet)
            rules = self.row_rules(batch, sheet, rules)
            context["form"] = MappingForm(
                sheet=sheet, everyone=self.everyone(batch), initial=self.initial(columns, rules)
            )
        return context

    @staticmethod
    def everyone(batch):
        """A Towbook read with the rentals box unticked."""
        pulled = getattr(batch, "towbook", None)
        return bool(pulled and not pulled.rentals_only)

    @staticmethod
    def row_rules(batch, sheet, saved):
        """Which rows to offer.

        What this import was last previewed with stands. A read from Towbook takes every row: who
        to bring in was chosen at sign-in. A new upload gets the remembered rule, but a remembered
        "every row" never takes in a "No".
        """
        if own := batch.mapping_used.get("row_rules"):
            return own
        if getattr(batch, "towbook", None):
            return {"all": True}
        values = sheet.values.get("rental", [])  # the extension's file says Yes or No there
        says_no = values is None or any(key == "no" for key, _, _ in values)
        return {} if saved.get("all") and says_no else saved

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
        if request.POST.get("action") == "commit":
            pulled = getattr(batch, "towbook", None)
            if pulled and pulled.practice and not in_test_mode():
                messages.error(request, MADE_UP)
            elif not services.start_commit(batch, request.user):
                messages.error(request, BUSY)
            return here
        try:
            if request.POST.get("action") == "reread":
                self.reread(batch)
                return here
            sheet = services.look(batch, request.POST.get("rule_column", ""))
        except read.Busy:
            return self.held(batch)
        except (read.Unreadable, KeyError):
            return here  # the page says why
        if request.POST.get("headings") != sheet.signature:
            messages.error(request, "The headings are not the ones shown. Check the columns again.")
            return here
        if request.POST.get("action") == "values":
            form = self.values_form(batch, sheet)
            return self.render_to_response(
                self.get_context_data(batch=batch, sheet=sheet, form=form)
            )
        columns, _ = services.saved_mapping(sheet)
        form = MappingForm(
            request.POST,
            sheet=sheet,
            everyone=self.everyone(batch),
            initial=self.initial(columns, {}),
        )
        if not form.is_valid():
            context = self.get_context_data(batch=batch, sheet=sheet, form=form)
            return self.render_to_response(context)
        data = form.cleaned_data
        if not services.start_preview(batch, sheet, data["columns"], data["rules"]):
            messages.error(request, BUSY)
        return here

    def held(self, batch):
        """While another file is being read: a page holding what was chosen, to send again.

        It does not wait longer. Each waiting request holds one of the web server's 8 threads
        (ops/compose.yaml), and a read can take two minutes (read.TIME_LIMIT).
        """
        posted = self.request.POST
        kept = [
            (name, value)
            for name, values in posted.lists()
            if name not in ("csrfmiddlewaretoken", "action")
            for value in values
        ]
        context = self.get_context_data(batch=batch, kept=kept, action=posted.get("action", ""))
        return self.render_to_response(context)

    def values_form(self, batch, sheet):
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
        return MappingForm(
            sheet=sheet, everyone=self.everyone(batch), initial=self.initial(columns, rules)
        )

    def reread(self, batch):
        """Another sheet or heading row."""
        try:
            sheets = read.sheet_names(batch.read_file(), batch.file.name)
        except read.Busy:
            raise  # post() keeps what was chosen
        except read.Unreadable:
            return
        form = SheetForm(self.request.POST, sheets=sheets)
        if not form.is_valid():
            messages.error(self.request, "Choose a row from 1 to 20.")
            return
        services.change_sheet(batch, form.cleaned_data["sheet"], form.cleaned_data["header_row"])


def _people(ids):
    """The contacts of a "two people" conflict as they are now: a merged one by its keeper."""
    found = Contact.objects.filter(pk__in=ids)
    return list(Contact.objects.filter(pk__in={c.merged_into_id or c.pk for c in found}))


class ConflictsView(UnfoldModelAdminViewMixin, TemplateView):
    """Where an imported file and the contacts disagree, for a person to settle."""

    title = "Import conflicts"
    permission_required = "accounts.run_import"
    template_name = "admin/imports/conflicts.html"

    def chosen_batch(self):
        batch = self.request.GET.get("batch", "")
        return int(batch) if batch.isdigit() else None

    def get_context_data(self, **kwargs):
        rows = ImportRow.objects.filter(batch__committed_at__isnull=False).exclude(conflicts=[])
        if batch := self.chosen_batch():
            rows = rows.filter(batch_id=batch)
        rows = rows.select_related("batch", "contact").order_by(
            "-batch__ts", "-batch", "row_number"
        )
        page = Paginator(rows, ROWS_A_PAGE).get_page(self.request.GET.get("p"))
        for row in page:
            row.items = [self.shown(row, item) for item in row.conflicts]
        return super().get_context_data(page=page, batch=self.chosen_batch(), **kwargs)

    @staticmethod
    def shown(row, item):
        field = item["field"]
        if field in match.NAMES:
            return {
                **item,
                "label": field.replace("_", " ").capitalize(),
                "current": getattr(row.contact, field) if row.contact else item["current"],
            }
        people = _people(item["ids"])
        merge = ""
        if len(people) == 2:
            chosen = urlencode([("id", person.pk) for person in people])
            merge = f"{reverse('admin:contacts_contact_merge')}?{chosen}"
        return {**item, "people": people, "merge": merge}

    def post(self, request, *args, **kwargs):
        row, field = request.POST.get("row", ""), request.POST.get("field", "")
        choice = request.POST.get("choice", "")
        settled = (
            row.isdigit()
            and choice in ("use", "keep", "dismiss")
            and services.resolve_conflict(int(row), field, choice, request.user)
        )
        if not settled:
            messages.error(request, "That difference has already been settled.")
        here = reverse("admin:imports_importbatch_conflicts")
        batch = self.chosen_batch()
        return redirect(f"{here}?batch={batch}" if batch else here)
