"""The campaign screens (tasks D3, D5, D6): write it, check who gets it, send it.

Writing is the admin's form, for drafts only. Everything else is one page, "Check and send", with
plain buttons: no script of our own.
"""

import csv
from datetime import datetime
from zoneinfo import ZoneInfo

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST
from taggit.models import Tag
from unfold.admin import ModelAdmin
from unfold.widgets import (
    UnfoldAdminCheckboxSelectMultipleWidget,
    UnfoldAdminSelectWidget,
    UnfoldAdminTextareaWidget,
    UnfoldAdminTextInputWidget,
    UnfoldBooleanWidget,
)

from apps.contacts.export import safe_cell
from apps.contacts.filters import UnknownFilter
from apps.contacts.models import Contact, Group
from apps.core import activity
from apps.core.models import Channel, SiteSettings

from . import campaigns, marketing, reports
from .models import Campaign, Recipient, Template
from .render import MergeError

SEND_PERM = "accounts.send_campaign"

# Why somebody is left out, and what can be done about it.
WHY = {
    "no_address": (
        "No phone number or email on file",
        "Add it on their contact page, or ask for it next time they rent.",
    ),
    "not_textable": ("The number cannot get texts", "Ask them for a US mobile number."),
    "marked_bad": (
        "The number or address is marked as not working",
        "Ask them for a new one and add it on their contact page.",
    ),
    "bad_address": ("The address cannot be read", "Correct it on their contact page."),
    "no_consent": (
        "Have not said yes to offers",
        "They must say yes themselves: on the offers sign-up page, with the offers box in the "
        "website chat, or to your team, who press Record opt-in on their contact page. They then "
        "reply YES to the confirmation text (or press the button in the confirmation email).",
    ),
    "unsubscribed": ("Asked for no more offers", "Do not contact them about offers."),
    "opted_out": (
        "Asked us to stop",
        "Do not message them. Only they can start again (by texting START after a STOP).",
    ),
    "do_not_contact": ("Marked Do not contact", "Leave them alone."),
    "stopped_elsewhere": (
        "Asked us to stop on another of their numbers or addresses",
        "Do not send them offers.",
    ),
    "maybe_no": (
        "Sent a reply that may be asking us to stop",
        "Open it under Replies and press It is not a no, or Stop messaging them.",
    ),
    "frequency_cap": (
        "Already had as many offer texts as allowed for now",
        "Include them in a later campaign.",
    ),
    "test_mode": (
        "Test mode is on and they are not on the test list",
        "This protects you while testing. The owner switches test mode off when you are ready.",
    ),
    "sms_not_registered": (
        "Offer texts are not switched on yet",
        "The phone carriers must approve the marketing registration; then an Admin types the "
        "Twilio messaging service for offers under Connect your accounts and switches marketing "
        "texts on in Company settings.",
    ),
    "email_not_ready": (
        "Offer emails are not set up yet",
        "Add the company's legal name and postal address under Connect your accounts.",
    ),
    "no_footer": ("The text does not say how to stop", "Add: Reply STOP to opt out."),
    "no_hours": ("Their area code has no allowed sending hour", "Call them instead."),
    "cancelled": ("The campaign was cancelled", ""),
    "restore": ("Cancelled because the database was restored", ""),
}


def why_words(code):
    return WHY.get(code, (f"Refused when sending ({code})", ""))


class CampaignForm(forms.ModelForm):
    start_from = forms.ModelChoiceField(
        label="Start from a saved message",
        queryset=Template.objects.filter(category=Template.Category.MARKETING),
        required=False,
        widget=UnfoldAdminSelectWidget,
        help_text="Optional. Leave the message below empty to copy the saved one.",
    )
    everyone = forms.BooleanField(
        label="Everyone in contacts", required=False, widget=UnfoldBooleanWidget
    )
    groups = forms.ModelMultipleChoiceField(
        label="Or these groups",
        queryset=Group.objects.all(),
        required=False,
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
    )
    tags = forms.MultipleChoiceField(
        label="Or people with these tags",
        required=False,
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
    )
    source = forms.ChoiceField(
        label="Only those who came from",
        choices=[("", "Anywhere"), *Contact.Source.choices],
        required=False,
        widget=UnfoldAdminSelectWidget,
    )
    created_after = forms.DateField(
        label="Only those added on or after",
        required=False,
        widget=UnfoldAdminTextInputWidget(attrs={"type": "date"}),
    )
    created_before = forms.DateField(
        label="Only those added on or before",
        required=False,
        widget=UnfoldAdminTextInputWidget(attrs={"type": "date"}),
    )

    class Meta:
        model = Campaign
        fields = ["name", "channel", "subject", "body"]
        labels = {"channel": "Send by", "body": "Message"}
        help_texts = {
            "name": "For you only, for example: Spring offer on mini excavators.",
            "subject": "Email only.",
            "body": "Write {first_name|there} where the person's first name should go. "
            "For texts, 'Reply STOP to opt out.' is added at the end for you.",
        }
        widgets = {
            "name": UnfoldAdminTextInputWidget,
            "channel": UnfoldAdminSelectWidget,
            "subject": UnfoldAdminTextInputWidget,
            "body": UnfoldAdminTextareaWidget,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "tags" not in self.fields:  # the read-only form
            return
        self.fields["tags"].choices = [(t.name, t.name) for t in Tag.objects.order_by("name")]
        self.fields["body"].required = False
        if not Group.objects.exists():
            self.fields["groups"].help_text = "There are no groups yet. Make one under Groups."
        if not self.fields["tags"].choices:
            self.fields["tags"].help_text = "No contact has a tag yet."
        chosen = self.instance.audience or {}
        for name in ("everyone", "groups", "tags", "source", "created_after", "created_before"):
            self.initial.setdefault(name, chosen.get(name))
        self.initial.setdefault("start_from", self.instance.template_id)

    def clean(self):
        data = super().clean()
        channel, template = data.get("channel"), data.get("start_from")
        data["body"] = (data.get("body") or "").replace("\r\n", "\n")
        if template and template.channel != channel:
            self.add_error("start_from", "That saved message is for the other way of sending.")
        elif template:
            data["body"] = data["body"] or template.body
            data["subject"] = data.get("subject") or template.subject
        if channel == Channel.SMS:
            data["subject"] = ""
        elif not data.get("subject"):
            self.add_error("subject", "An email needs a subject.")
        if not data["body"].strip():
            self.add_error("body", "Write the message.")
        for name in ("subject", "body"):
            try:
                marketing.check_fields(data.get(name) or "")
            except (MergeError, ValueError) as error:
                self.add_error(name, ValidationError(str(error)))
        return data

    def _post_clean(self):
        self.instance.template = self.cleaned_data.get("start_from")
        data = self.cleaned_data
        after, before = data.get("created_after"), data.get("created_before")
        self.instance.audience = {
            "everyone": bool(data.get("everyone")),
            "groups": [group.pk for group in data.get("groups") or []],
            "tags": list(data.get("tags") or []),
            "source": data.get("source") or "",
            "created_after": after.isoformat() if after else "",
            "created_before": before.isoformat() if before else "",
        }
        super()._post_clean()


@admin.register(Campaign)
class CampaignAdmin(ModelAdmin):
    form = CampaignForm
    list_display = ("name", "channel", "status", "when", "people", "replies", "open_page")
    list_filter = ("status", "channel")
    search_fields = ("name", "body")
    warn_unsaved_form = True
    fieldsets = (
        ("1. What", {"fields": ("name", "channel", "start_from", "subject", "body")}),
        (
            "2. Who",
            {
                "fields": (
                    "everyone",
                    "groups",
                    "tags",
                    "source",
                    "created_after",
                    "created_before",
                ),
                "description": "Pick everyone, or any groups and tags. The last three only narrow "
                "the choice. Only people who said yes to offers are ever written to. Press Save "
                "to see who that is, a preview and the cost. Saving sends nothing.",
            },
        ),
    )

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.status != Campaign.Status.DRAFT:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.status != Campaign.Status.DRAFT:
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)  # it would delete a sent one
        return actions

    def change_view(self, request, object_id, form_url="", extra_context=None):
        sent = Campaign.objects.exclude(status=Campaign.Status.DRAFT)
        if object_id.isdigit() and sent.filter(pk=object_id).exists():
            return redirect("admin:messaging_campaign_review", int(object_id))
        return super().change_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
            obj.save()
            return
        # Only a draft may be written, even if it was sent while this form was open.
        row = Campaign.objects.select_for_update().get(pk=obj.pk)
        if row.status != Campaign.Status.DRAFT:
            raise PermissionDenied
        obj.save()

    def response_add(self, request, obj, post_url_continue=None):
        return redirect("admin:messaging_campaign_review", obj.pk)

    def response_change(self, request, obj):
        return redirect("admin:messaging_campaign_review", obj.pk)

    @admin.display(description="Started or booked for")
    def when(self, row):
        moment = row.started_at or row.scheduled_at
        return _eastern(moment) if moment else "-"

    @admin.display(description="Sent to")
    def people(self, row):
        if not row.started_at:
            return "-"
        gone = row.recipients.filter(status__in=(Recipient.Status.SENT, Recipient.Status.DELIVERED))
        return f"{gone.count()} of {row.recipients.count()}"

    @admin.display(description="Replied")
    def replies(self, row):
        if not row.started_at:
            return "-"
        return reports.answers(row).values("reply_to_id").distinct().count()

    @admin.display(description="")
    def open_page(self, row):
        link = reverse("admin:messaging_campaign_review", args=[row.pk])
        words = "Check and send" if row.status == Campaign.Status.DRAFT else "Report"
        return format_html('<a class="text-primary-600" href="{}">{}</a>', link, words)

    def get_urls(self):
        view = self.admin_site.admin_view
        return [
            path("<int:pk>/review/", view(self.review), name="messaging_campaign_review"),
            path("<int:pk>/do/", view(require_POST(self.do)), name="messaging_campaign_do"),
            path("<int:pk>/export/", view(self.export), name="messaging_campaign_export"),
            *super().get_urls(),
        ]

    def export(self, request, pk):
        """The report, one line for each number of the set, as a spreadsheet."""
        if not (self.has_view_permission(request) and request.user.has_perm("accounts.run_import")):
            raise PermissionDenied
        campaign = Campaign.objects.filter(pk=pk).first()
        if campaign is None:
            raise Http404
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="campaign-{campaign.pk}.csv"'
        response.write("\ufeff")  # so that Excel reads it
        out = csv.writer(response)
        out.writerow(EXPORT_COLUMNS)
        rows = reports.people(campaign)
        for row in rows:
            out.writerow([safe_cell(value) for value in _line(row)])
        activity.log("campaign.exported", request=request, obj=campaign, count=len(rows))
        return response

    def review(self, request, pk):
        if not self.has_view_permission(request):
            raise PermissionDenied
        campaign = Campaign.objects.filter(pk=pk).first()
        if campaign is None:
            raise Http404
        site = SiteSettings.load()
        context = {
            **self.admin_site.each_context(request),
            "opts": Campaign._meta,
            "title": campaign.name,
            "campaign": campaign,
            "site": site,
            "may_send": request.user.has_perm(SEND_PERM),
            "draft": campaign.status == Campaign.Status.DRAFT,
            "test_mode": site.test_mode or settings.FORCE_TEST_MODE,
            "when": _eastern(campaign.scheduled_at) if campaign.scheduled_at else "",
        }
        if context["draft"] or campaign.status == Campaign.Status.SCHEDULED:
            context.update(_forecast(campaign, site))
        else:
            context.update(_results(campaign))
        if campaign.started_at:
            context.update(_report(campaign))
            context["may_export"] = request.user.has_perm("accounts.run_import")
        if context["may_send"]:
            context["destinations"] = campaigns.destinations(campaign.channel, request.user, site)
        return TemplateResponse(request, "admin/messaging/campaign_review.html", context)

    def do(self, request, pk):
        """One of the buttons of the check-and-send page."""
        if not request.user.has_perm(SEND_PERM):
            raise PermissionDenied
        campaign = Campaign.objects.filter(pk=pk).first()
        if campaign is None:
            raise Http404
        what = request.POST.get("do")
        back = redirect("admin:messaging_campaign_review", pk)
        try:
            said = self._act(request, campaign, what)
        except campaigns.NotAllowed as refused:
            self.message_user(request, str(refused), messages.ERROR)
            return back
        self.message_user(request, said, messages.SUCCESS)
        return back

    def _act(self, request, campaign, what):
        actor = request.user
        approved = request.POST.get("approved") == "yes"
        match what:
            case "test":
                campaigns.send_test(campaign, actor, request.POST.get("to", ""))
                return "The test is on its way. It can take a minute."
            case "send":
                campaigns.schedule(campaign, actor, approved=approved)
                return "Sending has started. Messages go out steadily, in allowed hours only."
            case "schedule":
                when = _parse(request.POST.get("when", ""))
                campaigns.schedule(campaign, actor, approved=approved, when=when)
                return f"Booked for {_eastern(when)}."
            case "unschedule":
                campaigns.unschedule(campaign, actor)
                return "It is a draft again."
            case "pause":
                campaigns.pause(campaign, actor)
                return "Paused. Nothing more goes until you press Resume."
            case "resume":
                campaigns.resume(campaign, actor)
                return "Resumed. Messages continue within 15 minutes."
            case "cancel":
                if request.POST.get("sure") != "yes":
                    raise campaigns.NotAllowed("Tick the box to confirm you want to cancel.")
                campaigns.cancel(campaign, actor)
                return "Cancelled. Nothing more will be sent."
        raise Http404


def _eastern(moment):
    zone = ZoneInfo(SiteSettings.load().business_tz)
    return timezone.localtime(moment, zone).strftime("%b %-d, %Y at %-I:%M %p Eastern")


def _parse(typed):
    """A date and time box, read on the company's clock."""
    try:
        moment = datetime.fromisoformat(typed)
    except ValueError:
        raise campaigns.NotAllowed("Choose the day and time to send.") from None
    return moment.replace(tzinfo=ZoneInfo(SiteSettings.load().business_tz))


def _forecast(campaign, site):
    try:
        found = campaigns.evaluate(campaign, site)
    except UnknownFilter as error:
        return {"stops": [f"A chosen group has a saved filter that cannot be read: {error}"]}
    left_out = [
        {
            "why": why_words(code)[0],
            "fix": why_words(code)[1],
            "count": len(people),
            "people": people[:10],
        }
        for code, people in sorted(found.left_out().items(), key=lambda kv: -len(kv[1]))
    ]
    receiving = found.receiving
    examples = receiving or found.rows
    return {
        "chosen": found.chosen,
        "receiving": len(receiving),
        "said_yes": found.said_yes,
        "later": sum(row.later for row in receiving),
        "from_when": _hours_wait(
            campaign.channel, [row.address for row in receiving if row.later], site
        ),
        "left_out": left_out,
        "cost": campaigns.cost(campaign, found, site),
        "examples": examples[:3],
        "nameless": sum(not row.values["first_name"] for row in receiving),
        "stops": campaigns.blockers(campaign, found, site),
    }


EXPORT_COLUMNS = (
    "Name",
    "Number or email",
    "What happened",
    "Why left out",
    "Sent",
    "Replied",
    "Their reply",
    "Opted out",
    "Leads after",
    "Rentals after",
    "Rental money",
)
SHOWN = 50  # of those who did something, on the report page


def _line(row):
    person, reply = row["recipient"], row["reply"]
    return (
        str(person.contact),
        person.address,
        person.get_status_display(),
        why_words(person.skip_reason)[0] if person.skip_reason else "",
        _eastern(row["sent"]) if row["sent"] else "",
        "yes" if reply else "no",
        (reply.body or reply.subject) if reply else "",
        "yes" if person.opted_out_at else "no",
        row["leads"],
        row["rentals"],
        row["money"],
    )


def _report(campaign):
    leads_of = reports.followed([campaign])
    people = reports.people(campaign, leads_of)
    did = [row for row in people if row["reply"] or row["leads"] or row["recipient"].opted_out_at]
    # Money first, then leads, then replies.
    did.sort(key=lambda row: (-row["money"], -row["rentals"], -row["leads"], not row["reply"]))
    return {
        "report": reports.summary(campaign, leads_of),
        "did": did[:SHOWN],
        "more": max(len(did) - SHOWN, 0),
        "window": reports.FOLLOWED_WITHIN.days,
    }


def _hours_wait(channel, addresses, site):
    """When the first of these may be written to, if none may be now because of the hour."""
    if site.sending_paused:
        return ""
    now = timezone.now()
    moments = (marketing.next_allowed(channel, address, site, now) for address in addresses)
    first = min((moment for moment in moments if moment), default=None)
    return _eastern(first) if first and first > now else ""


def _results(campaign):
    statuses, skipped = campaigns.progress(campaign)
    holding = ()
    if campaign.status == Campaign.Status.SENDING:
        unsent = (Recipient.Status.PENDING, Recipient.Status.QUEUED)
        holding = campaign.recipients.filter(status__in=unsent).values_list("address", flat=True)
    return {
        "holding_until": _hours_wait(campaign.channel, holding, SiteSettings.load()),
        "counts": [(Recipient.Status(s).label, n) for s, n in sorted(statuses.items())],
        "skipped": [(why_words(code)[0], n) for code, n in skipped.items()],
        "total": sum(statuses.values()),
        "live": campaign.status
        in (Campaign.Status.SENDING, Campaign.Status.PAUSED, Campaign.Status.SCHEDULED),
    }
