"""The Leads tab. Everyone works leads; Managers and Admins export them; Admins delete them."""

import functools
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Case, Q, Value, When
from django.http import HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.http import url_has_allowed_host_and_scheme
from import_export.admin import ExportActionMixin
from import_export.formats.base_formats import CSV
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.import_export.forms import ExportForm
from unfold.decorators import display
from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget

from apps.consent import services as consent
from apps.contacts.services import do_not_contact
from apps.core import activity, normalize
from apps.core.models import SiteSettings
from apps.messaging import reports as campaign_reports
from apps.messaging.inbound import replies_for

from .alerts import send_test
from .export import LeadResource
from .forms import LeadForm
from .history import boxes_for, opt_outs_for
from .matching import match_contact, near_matches
from .models import Alert, Lead, LeadNote, Spend
from .money import PERIODS, report
from .tasks import defer_alert

# What the buttons on a lead's page and row may set.
MARKS = (
    Lead.Status.CONTACTED,
    Lead.Status.NO_CONNECT,
    Lead.Status.QUOTED,
    Lead.Status.PENDING,
    Lead.Status.INQUIRING,
    Lead.Status.CONVERTED,
    Lead.Status.LOST,
)


def _replies(lead):
    """What this person has written back, by the lead's phone and email or its contact."""
    addresses = [("sms", lead.phone), ("email", lead.email)]
    return replies_for(addresses, contact=lead.contact)


@transaction.atomic
def stop_contacting(lead, actor):
    """Opt out the lead's own phone and email, and its contact with all of theirs."""
    if lead.contact:
        do_not_contact(lead.contact, actor)
    for channel, address in (("sms", lead.phone), ("email", lead.email)):
        if address:
            consent.withdraw(
                channel,
                address,
                consent.Reason.DO_NOT_CONTACT,
                consent.Scope.ALL,
                consent.Source.STAFF,
                actor=actor,
            )


def _office_time(view):
    """Staff read and type times in the business's time zone; the database keeps UTC."""

    @functools.wraps(view)
    def inside(self, request, *args, **kwargs):
        with timezone.override(ZoneInfo(SiteSettings.load().business_tz)):
            response = view(self, request, *args, **kwargs)
            if hasattr(response, "render"):
                response.render()
        return response

    return inside


def _waited(since):
    minutes = int((timezone.now() - since).total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h"


def _links(lead):
    """Call and email, as links a phone or mail program opens."""
    links = []
    if any(c.isdigit() for c in lead.phone):
        links.append(("tel:" + lead.phone, "Call " + lead.phone))
    if lead.email:
        links.append(("mailto:" + lead.email, "Email " + lead.email))
    return links


def _amount(typed):
    """The dollars typed beside "Mark converted": None for nothing, ValueError for nonsense."""
    typed = typed.strip().replace("$", "").replace(",", "")
    if not typed:
        return None
    try:
        amount = Decimal(typed).quantize(Decimal("0.01"))
    except InvalidOperation as error:
        raise ValueError(typed) from error
    if not (amount.is_finite() and 0 <= amount < 10**8):
        raise ValueError(typed)
    return amount


class ContactedFilter(admin.SimpleListFilter):
    title = "contacted"
    parameter_name = "contacted"

    def lookups(self, request, model_admin):
        return [("no", "Not contacted yet"), ("yes", "Contacted or closed")]

    def queryset(self, request, queryset):
        if self.value() == "no":
            return queryset.filter(Lead.uncontacted())
        if self.value() == "yes":
            return queryset.exclude(Lead.uncontacted())
        return queryset


def _follow_up_due():
    return Q(follow_up_at__lte=timezone.now())


class FollowUpFilter(admin.SimpleListFilter):
    title = "follow up"
    parameter_name = "follow_up"

    def lookups(self, request, model_admin):
        return [("due", "Due now")]

    def queryset(self, request, queryset):
        return queryset.filter(_follow_up_due()) if self.value() == "due" else queryset


def _staff():
    return get_user_model().objects.filter(is_active=True, is_staff=True).order_by("email")


class AssignedFilter(admin.SimpleListFilter):
    title = "assigned to"
    parameter_name = "assigned"

    def lookups(self, request, model_admin):
        others = [(str(user.pk), str(user)) for user in _staff() if user != request.user]
        return [("me", "Me"), ("nobody", "Nobody"), *others]

    def queryset(self, request, queryset):
        value = self.value() or ""
        if value == "me":
            return queryset.filter(assigned_to=request.user)
        if value == "nobody":
            return queryset.filter(assigned_to=None)
        if value.isdigit():
            return queryset.filter(assigned_to=value)
        return queryset


class NoteInline(TabularInline):
    """Notes are added, never rewritten."""

    model = LeadNote
    fields = ("body", "author", "ts")
    readonly_fields = ("author", "ts")
    extra = 1

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Lead)
class LeadAdmin(ExportActionMixin, ModelAdmin):
    form = LeadForm
    inlines = [NoteInline]
    list_display = (
        "who",
        "contacted",
        "source",
        "status",
        "received",
        "assigned_to",
    )
    list_display_links = ("who",)
    list_filter = (
        ContactedFilter,
        FollowUpFilter,
        "source",
        "status",
        "wants_person",
        AssignedFilter,
    )
    list_select_related = ("equipment", "assigned_to")
    search_fields = ("name", "phone", "email", "zip", "contract_number")
    search_help_text = "Name, phone, email, ZIP or contract number"
    actions = ["assign_to_me"]
    list_before_template = "admin/leads/lead/quick_form.html"
    change_form_template = "admin/leads/lead/change_form.html"
    # Export: CSV only, with a byte order mark so that Excel reads it.
    resource_classes = [LeadResource]
    export_form_class = ExportForm
    to_encoding = "utf-8-sig"
    show_change_form_export = False

    # What cannot wait comes first: uncontacted leads that want a person or are due, then the
    # other uncontacted ones, then anything else that is due. Newest first within each.
    def get_queryset(self, request):
        urgent = Lead.uncontacted() & (Q(wants_person=True) | _follow_up_due())
        waiting = Case(
            When(urgent, then=Value(3)),
            When(Lead.uncontacted(), then=Value(2)),
            When(_follow_up_due(), then=Value(1)),
            default=Value(0),
        )
        return (
            Lead.objects.annotate(waiting=waiting)
            .select_related("equipment", "assigned_to")
            .prefetch_related("attachments", "notes")
            .order_by(*self.get_ordering(request))
        )

    def get_ordering(self, request):
        return ["-waiting", "-created_at", "-pk"]

    def get_object(self, request, object_id, from_field=None):
        if request.method == "POST" and str(object_id).isdigit():
            # Held until the save commits, so that the chat's next answer applies on top.
            Lead.objects.select_for_update().filter(pk=object_id).first()
        return super().get_object(request, object_id, from_field)

    def get_search_results(self, request, queryset, search_term):
        # A phone number typed any way finds the stored one.
        digits = "".join(c for c in search_term if c.isdigit())
        if len(digits) >= 7 and all(c.isdigit() or c in " ()+-." for c in search_term):
            number = normalize.phone(search_term)
            return queryset.filter(phone__contains=number.e164 if number else digits), False
        return super().get_search_results(request, queryset, search_term)

    def get_fieldsets(self, request, obj=None):
        who = ["name", "phone", "email", "source"]
        work = ["status", "loss_reason", "assigned_to", "follow_up_at", "contract_number"]
        work.append("rental_amount")
        job = [
            "equipment",
            "attachments",
            "operator",
            "fulfilment",
            "zip",
            "start_at",
            "end_at",
            "job_notes",
        ]
        return [
            ("Customer", {"fields": who}),
            ("Follow up", {"fields": work}),
            ("The job", {"fields": job}),
        ]

    def get_readonly_fields(self, request, obj=None):
        return ["source"] if obj else []  # where a lead came from does not change

    def _taken(self, lead, user):
        """Whoever converts a lead is on record, and picks it up if nobody had."""
        fields = []
        if lead.status == Lead.Status.CONVERTED and lead.converted_at is None:
            lead.converted_by = user
            fields.append("converted_by")
            if lead.assigned_to_id is None:
                lead.assigned_to = user
                fields.append("assigned_to")
        return fields

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        for name in ("equipment", "assigned_to", "attachments"):
            widget = form.base_fields[name].widget
            for what in ("add", "change", "delete", "view"):
                setattr(widget, f"can_{what}_related", False)
        form.base_fields["assigned_to"].queryset = _staff()
        if obj is None:
            source = form.base_fields["source"]
            source.choices = [c for c in Lead.Source.choices if c[0] != Lead.Source.CHAT]
            source.initial = Lead.Source.PHONE
        return form

    def formfield_for_manytomany(self, db_field, request=None, **kwargs):
        if db_field.name == "attachments":
            kwargs["widget"] = UnfoldAdminCheckboxSelectMultipleWidget
        return super().formfield_for_manytomany(db_field, request=request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.contact_id = match_contact(obj.phone, obj.email)
            self._taken(obj, request.user)
            obj.save()
            # The team hears of a lead added by hand as of any other.
            defer_alert(obj.pk)
            return
        # Only what was edited is written (see LeadForm).
        edited = [f.name for f in obj._meta.concrete_fields if f.name in form.changed_data]
        if {"phone", "email"} & set(edited):
            obj.contact_id = match_contact(obj.phone, obj.email)
            edited.append("contact")
        if "status" in edited:
            edited += self._taken(obj, request.user)
        if edited:
            obj.save(update_fields=edited)

    def save_formset(self, request, form, formset, change):
        for note in formset.save(commit=False):
            note.author = request.user
            note.save()

    def get_urls(self):
        mark = self.admin_site.admin_view(self.mark_view)
        stop = self.admin_site.admin_view(self.do_not_contact_view)
        return [
            path("<int:pk>/mark/", mark, name="leads_lead_mark"),
            path("<int:pk>/do-not-contact/", stop, name="leads_lead_do_not_contact"),
            *super().get_urls(),
        ]

    def do_not_contact_view(self, request, pk):
        """Honour a "no" from the lead's page: GET asks, POST does it."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        lead = get_object_or_404(Lead, pk=pk)
        if request.method == "POST":
            stop_contacting(lead, request.user)
            self.message_user(request, f"{lead} marked Do not contact.", messages.SUCCESS)
            return redirect("admin:leads_lead_change", pk)
        context = {
            **self.admin_site.each_context(request),
            "title": "Do not contact",
            "opts": self.model._meta,
            "lead": lead,
        }
        return TemplateResponse(request, "admin/leads/lead/do_not_contact.html", context)

    @transaction.atomic
    def mark_view(self, request, pk):
        """One button, one change of status."""
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied
        lead = get_object_or_404(Lead.objects.select_for_update(), pk=pk)
        status = request.POST.get("status")
        back = request.POST.get("next", "")
        if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
            back = reverse("admin:leads_lead_change", args=[pk])
        if status not in MARKS:
            return redirect(back)
        # A page left open must not move a quoted or won lead back to "contacted".
        if status == Lead.Status.CONTACTED and lead.status not in Lead.OPEN:
            self.message_user(request, f"{lead} is already {lead.get_status_display().lower()}.")
            return redirect(back)
        fields = ["status", "loss_reason", "follow_up_at"]
        if status == Lead.Status.CONVERTED:
            try:
                amount = _amount(request.POST.get("rental_amount", ""))
            except ValueError:
                text = "Enter the rental amount as dollars, such as 450. Nothing was changed."
                self.message_user(request, text, messages.ERROR)
                return redirect(back)
            if amount is not None:
                lead.rental_amount = amount
                fields.append("rental_amount")
        lead.status = status
        fields += self._taken(lead, request.user)
        if lead.follow_up_at and lead.follow_up_at <= timezone.now():
            lead.follow_up_at = None  # followed up
        reason = request.POST.get("loss_reason", "").strip()
        lead.loss_reason = reason[:200] if status == Lead.Status.LOST else ""
        lead.save(update_fields=fields)
        self.message_user(request, f"{lead}: {lead.get_status_display()}.", messages.SUCCESS)
        return redirect(back)

    @_office_time
    def changelist_view(self, request, extra_context=None):
        return super().changelist_view(request, extra_context)

    @_office_time
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        return super().changeform_view(request, object_id, form_url, extra_context)

    @_office_time
    def export_action(self, request, *args, **kwargs):
        return super().export_action(request, *args, **kwargs)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        lead = (
            self.get_queryset(request).filter(pk=object_id).first() if object_id.isdigit() else None
        )
        if lead:
            extra_context = {**(extra_context or {}), **self._panel(request, lead)}
        return super().change_view(request, object_id, form_url, extra_context)

    def _panel(self, request, lead):
        """What is shown around the form: the flag, contact, consent and transcript."""
        near = near_matches(lead)
        merge = lead.contact_id and request.user.has_perm("contacts.change_contact")
        session = lead.chat_session
        return {
            "lead": lead,
            "waited": _waited(lead.created_at) if lead.is_uncontacted else "",
            "links": _links(lead),
            "marks": [
                (status.value, status.label)
                for status in MARKS
                if status != Lead.Status.CONTACTED or lead.status in Lead.OPEN
            ],
            "near": [
                (
                    contact,
                    f"{reverse('admin:contacts_contact_merge')}?id={lead.contact_id}"
                    f"&id={contact.pk}"
                    if merge
                    else "",
                )
                for contact in near
            ],
            "boxes": [(event.text.get_key_display(), event) for event in boxes_for(lead).values()],
            "opt_outs": opt_outs_for(lead),
            "replies": _replies(lead)[:50],
            "alerts": lead.alerts.order_by("ts", "pk"),
            "transcript": session.messages.order_by("n") if session else [],
        }

    def get_export_formats(self):
        return [CSV]

    def has_export_permission(self, request):
        # As for contacts: a copy of every customer is not for Staff.
        return request.user.has_perm("accounts.run_import")

    def get_export_data(self, file_format, request, queryset, **kwargs):
        data = super().get_export_data(file_format, request, queryset, **kwargs)
        activity.log("leads.exported", request=request, count=queryset.count())
        return data

    @admin.action(description="Assign to me", permissions=["change"])
    def assign_to_me(self, request, queryset):
        count = 0
        for lead in queryset:  # one by one, so that the change history records each
            lead.assigned_to = request.user
            lead.save(update_fields=["assigned_to"])
            count += 1
        self.message_user(request, f"Assigned {count} lead(s) to you.")

    # The first cell is all a phone shows without scrolling sideways, so it says what is asked.
    @display(description="Lead", ordering="name")
    def who(self, lead):
        flags = []
        if lead.wants_person:
            flags.append(("text-orange-600", "Wants a person"))
        elif lead.source == Lead.Source.CHAT and not lead.complete:
            flags.append(("text-blue-600", "Unfinished chat"))
        if lead.follow_up_at and lead.follow_up_at <= timezone.now():
            flags.append(("text-red-600", "Follow up due"))
        job = [lead.equipment.name] if lead.equipment else []
        if lead.start_at:
            job.append(timezone.localtime(lead.start_at).strftime("from %a %b %-d"))
        return format_html(
            '<span class="flex flex-col items-start">{}{}<small>{}</small></span>',
            str(lead),
            format_html_join("", '<strong class="{}">{}</strong>', flags),
            ", ".join(job),
        )

    # The flag, the button and the links share one cell, so that a phone shows them all.
    @display(description="Contacted")
    def contacted(self, lead):
        flag = ""
        if lead.is_uncontacted:
            # The button posts the small form above the list, not the list's own.
            flag = format_html(
                '<strong class="text-red-600">Not contacted yet: {}</strong>'
                '<button type="submit" form="lead-quick" formaction="{}" name="status" value="{}" '
                'class="bg-primary-600 text-white font-semibold rounded-default px-3 py-1 '
                'whitespace-nowrap cursor-pointer">Mark contacted</button>',
                _waited(lead.created_at),
                reverse("admin:leads_lead_mark", args=[lead.pk]),
                Lead.Status.CONTACTED.value,
            )
        elif lead.first_contacted_at:
            flag = "Contacted"
        links = format_html_join(
            "", '<a class="underline whitespace-nowrap" href="{}">{}</a>', _links(lead)
        )
        return format_html('<div class="flex flex-col items-start gap-1">{}{}</div>', flag, links)

    @display(description="Received", ordering="created_at")
    def received(self, lead):
        return timezone.localtime(lead.created_at).strftime("%b %-d, %-I:%M %p")


@admin.register(Spend)
class SpendAdmin(ModelAdmin):
    """What was paid for leads, and the money page that sets it against rentals."""

    list_display = ("spent_on", "channel", "amount", "note")
    list_filter = ("channel",)
    list_before_template = "admin/leads/spend/dashboard_link.html"

    def get_urls(self):
        money = self.admin_site.admin_view(self.money_view)
        return [path("money/", money, name="leads_spend_money"), *super().get_urls()]

    def money_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        period = request.GET.get("days")
        period = period if period in PERIODS else "30"
        rows, total = report(period)
        context = {
            **self.admin_site.each_context(request),
            "title": "Money",
            "opts": self.model._meta,
            "period": period,
            "periods": PERIODS.items(),
            "rows": rows,
            "total": total,
            "may_add": self.has_add_permission(request),
        }
        if request.user.has_perm("messaging.view_campaign"):
            since = None
            if period != "all":
                since = timezone.now() - timedelta(days=int(period))
            context["offers"], context["offers_total"] = campaign_reports.overview(
                campaign_reports.started(since)
            )
            context["followed_days"] = campaign_reports.FOLLOWED_WITHIN.days
        return TemplateResponse(request, "admin/leads/spend/money.html", context)


@admin.register(Alert)
class AlertAdmin(ModelAdmin):
    """How each alert to the team went. Read only, with a button that sends a test."""

    list_display = ("ts", "kind", "lead", "channel", "address", "outcome", "reason_shown")
    list_filter = ("status", "kind", "channel")
    list_select_related = ("lead",)
    search_fields = ("address",)
    list_before_template = "admin/leads/alert/test_form.html"
    fields = ("ts", "kind", "lead", "channel", "address", "status", "reason_shown")
    readonly_fields = fields  # no form is built, so no list of leads to pick from

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @display(description="Outcome", label={"failed": "danger", "delivered": "success"})
    def outcome(self, alert):
        return alert.status, alert.get_status_display()

    @display(description="Why")
    def reason_shown(self, alert):
        return alert.why or "-"

    def changelist_view(self, request, extra_context=None):
        may_test = request.user.has_perm("accounts.manage_settings")
        extra_context = {**(extra_context or {}), "may_test": may_test}
        with timezone.override(ZoneInfo(SiteSettings.load().business_tz)):
            response = super().changelist_view(request, extra_context)
            if hasattr(response, "render"):
                response.render()
        return response

    def get_urls(self):
        test = self.admin_site.admin_view(self.test_view)
        return [path("send-test/", test, name="leads_alert_test"), *super().get_urls()]

    def test_view(self, request):
        if not request.user.has_perm("accounts.manage_settings"):
            raise PermissionDenied
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        count = send_test(request.user)
        activity.log("alerts.test_sent", request=request)
        text = f"Test alert queued to your email{' and the main number' if count > 1 else ''}."
        if count == 1:
            text += " No main number is set in Company settings."
        self.message_user(request, text + " Reload in a few seconds to see how it went.")
        return redirect("admin:leads_alert_changelist")
