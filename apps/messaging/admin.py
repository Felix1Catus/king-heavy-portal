"""Template screens (system and visitor templates are an Admin's alone, backend.md section 2),
and the replies people send us.
"""

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect
from django.urls import path, reverse
from django.views.decorators.http import require_POST
from unfold.admin import ModelAdmin

from apps.core import activity
from apps.core.models import Channel
from apps.leads.models import Lead

from . import campaign_admin, inbound  # noqa: F401  (campaign_admin registers itself)
from .models import Campaign, InboundMessage, Template
from .segments import encoding, segments


@admin.register(Template)
class TemplateAdmin(ModelAdmin):
    list_display = ("name", "channel", "category", "system_key", "length", "updated_at")
    list_filter = ("channel", "category")
    search_fields = ("name", "subject", "body")
    fields = (
        "name",
        "system_key",
        "channel",
        "category",
        "subject",
        "body",
        "length",
        "updated_at",
        "updated_by",
    )

    def _is_admin(self, request):
        return request.user.has_perm("accounts.manage_settings")

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.admin_only and not self._is_admin(request):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (obj.system_key or obj.admin_only and not self._is_admin(request)):
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        # "Delete selected" asks about no template in particular, so it would skip the rules above.
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def get_readonly_fields(self, request, obj=None):
        fields = ["system_key", "length", "updated_at", "updated_by"]
        if obj is not None and obj.system_key:
            fields += ["channel", "category"]  # the portal relies on both
        return fields

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "category":
            allowed = [Template.Category.MARKETING]
            if self._is_admin(request):
                allowed.append(Template.Category.VISITOR)
            kwargs["choices"] = [(value, value.label) for value in allowed]
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    @admin.display(description="Text length")
    def length(self, template):
        if template.pk is None or template.channel != Channel.SMS:
            return "-"
        return (
            f"{segments(template.body)} segment(s), {encoding(template.body)}, "
            "before fields are filled in"
        )

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


class WaitingFilter(admin.SimpleListFilter):
    title = "what to do"
    parameter_name = "todo"

    def lookups(self, request, model_admin):
        return [("answer", "Waiting for us"), ("decide", "Is it a no?")]

    def queryset(self, request, queryset):
        if self.value() == "answer":
            return queryset.waiting()
        if self.value() == "decide":
            return queryset.maybe_no()  # dealt with or not: offers to them wait
        return queryset


class CampaignFilter(admin.SimpleListFilter):
    title = "answering campaign"
    parameter_name = "campaign"

    def lookups(self, request, model_admin):
        sent = Campaign.objects.exclude(started_at=None).order_by("-started_at")[:30]
        return [(str(row.pk), row.name) for row in sent]

    def queryset(self, request, queryset):
        if self.value() and self.value().isdigit():
            return queryset.filter(reply_to__campaign_id=self.value())
        return queryset


@admin.register(InboundMessage)
class InboundMessageAdmin(ModelAdmin):
    """Read only, with three things to do about a reply. Anyone who may see it may honour a no."""

    list_display = ("received_at", "who", "words", "campaign", "kind", "todo")
    list_filter = (WaitingFilter, CampaignFilter, "channel", "keyword")
    list_select_related = ("contact", "reply_to__campaign")  # both also used by "todo"
    search_fields = ("from_address", "body", "contact__first_name", "contact__last_name")
    fields = (
        "received_at",
        "channel",
        "from_address",
        "contact",
        "subject",
        "body",
        "kind",
        "we_sent",
        "campaign",
        "todo",
        "reviewed_at",
        "reviewed_by",
    )
    readonly_fields = fields
    actions = ["mark_done", "stop_messaging"]
    change_form_before_template = "admin/messaging/reply_buttons.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="From", ordering="from_address")
    def who(self, row):
        return f"{row.contact} ({row.from_address})" if row.contact else row.from_address

    @admin.display(description="Message")
    def words(self, row):
        text = row.body or row.subject or "(no words)"
        return text if len(text) <= 80 else text[:79] + "…"

    @admin.display(description="Kind")
    def kind(self, row):
        return row.get_keyword_display() if row.keyword else "Reply"

    @admin.display(description="To do")
    def todo(self, row):
        if row.review_due and row.review_result == InboundMessage.Result.DONE:
            return "Dealt with. No offers until you say it is not a no"
        if row.review_result:
            return row.get_review_result_display()
        if row.keyword not in ("", InboundMessage.Keyword.YES):
            return "Nothing"
        if row.keyword and row.reply_to and row.reply_to.category == "confirmation":
            return "Nothing, they signed up"
        if row.review_due:
            return f"Decide if it is a no, by {row.review_due:%b %-d}"
        return "Answer them"

    @admin.display(description="Campaign")
    def campaign(self, row):
        offer = row.reply_to.campaign if row.reply_to else None
        return offer.name if offer else "-"

    @admin.display(description="We had sent them")
    def we_sent(self, row):
        return row.reply_to.body if row.reply_to else "Nothing recently"

    @admin.action(description="Mark as dealt with", permissions=["view"])
    def mark_done(self, request, queryset):
        for row in queryset:
            inbound.decide(row, InboundMessage.Result.DONE, request.user)
        self.message_user(request, f"{len(queryset)} marked as dealt with.")

    @admin.action(description="Stop messaging them", permissions=["view"])
    def stop_messaging(self, request, queryset):
        for row in queryset:
            inbound.decide(row, InboundMessage.Result.OPTED_OUT, request.user)
        self.message_user(request, f"We will not message {len(queryset)} of them again.")

    def get_urls(self):
        return [
            path(
                "<int:pk>/do/",
                self.admin_site.admin_view(require_POST(self.do)),
                name="messaging_inboundmessage_do",
            ),
            *super().get_urls(),
        ]

    def do(self, request, pk):
        """One of the buttons above a reply."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        row = InboundMessage.objects.filter(pk=pk).first()
        if row is None:
            raise Http404
        what = request.POST.get("do")
        back = redirect("admin:messaging_inboundmessage_change", pk)
        if what == "lead":
            if not request.user.has_perm("leads.add_lead"):
                raise PermissionDenied
            lead = _lead_from(row, request.user)
            return redirect("admin:leads_lead_change", lead.pk)
        if what not in InboundMessage.Result.values:
            raise Http404
        row = inbound.decide(row, what, request.user)
        self.message_user(request, f"{row.get_review_result_display()}.", messages.SUCCESS)
        if what == InboundMessage.Result.OPTED_OUT:
            return redirect(reverse("admin:messaging_inboundmessage_changelist"))
        return back


def _lead_from(row, actor):
    """A lead for whoever replied, or the one they already have open."""
    field = "phone" if row.channel == Channel.SMS else "email"
    lead = (
        Lead.objects.filter(**{field: row.from_address}, status__in=Lead.OPEN)
        .order_by("-created_at")
        .first()
    )
    if lead is None:
        contact = row.contact
        lead = Lead.objects.create(
            source=Lead.Source.MANUAL,
            contact=contact,
            name=str(contact)[:100] if contact else "",
            job_notes=f"Replied to us: {row.body}"[:2000],
            assigned_to=actor,
            **{field: row.from_address},
        )
        activity.log("lead.from_reply", actor=actor, obj=lead, reply=row.pk)
    inbound.decide(row, InboundMessage.Result.DONE, actor)
    return lead
