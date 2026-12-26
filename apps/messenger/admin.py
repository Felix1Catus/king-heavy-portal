"""The Messenger screens: who is answered and how, and the people who have written."""

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from unfold.admin import ModelAdmin

from apps.chat.models import ChatSession
from apps.core import activity
from apps.core.admin import tell_owner
from apps.core.models import Secret, SiteSettings
from apps.leads.models import Lead

from . import client
from .forms import TesterForm
from .models import MessengerSettings, MessengerThread

# Marking somebody a tester lifts test mode for them, so it is for whoever may turn that off.
MAY_PICK_TESTERS = "accounts.disable_test_mode"


def _panel():
    """What the settings page says about the connection."""
    site = SiteSettings.load()
    saved = set(Secret.objects.values_list("name", flat=True))
    keys = [
        (label, name in saved)
        for name, label in (
            (Secret.Name.META_APP_SECRET, "Meta app secret"),
            (Secret.Name.META_PAGE_TOKEN, "Facebook Page access token"),
            (Secret.Name.META_VERIFY_TOKEN, "Meta webhook verify token"),
        )
    ]
    return {
        "webhook_url": settings.PUBLIC_BASE_URL + reverse("messenger:webhook"),
        "keys": keys,
        "live": settings.PROVIDER_MESSENGER == "live",
        "test_mode": site.test_mode or settings.FORCE_TEST_MODE,
        "paused": site.sending_paused,
    }


@admin.register(MessengerSettings)
class MessengerSettingsAdmin(ModelAdmin):
    """The one row."""

    fields = ("mode", "greeting", "quiet_hours", "alert_unfinished", "page_id")
    change_form_outer_before_template = "admin/messenger/connect.html"

    def has_module_permission(self, request):
        return request.user.has_perm("accounts.manage_settings")

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("accounts.manage_settings")

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("accounts.manage_settings")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [
            path(
                "page-menu/",
                self.admin_site.admin_view(self.page_menu),
                name="messenger_messengersettings_page_menu",
            ),
            *super().get_urls(),
        ]

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_permission(request):
            raise PermissionDenied
        return redirect("admin:messenger_messengersettings_change", MessengerSettings.load().pk)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = {**(extra_context or {}), **_panel()}
        return super().changeform_view(request, object_id, form_url, extra_context)

    def page_menu(self, request):
        """Put the Get Started button and the menu on the Facebook Page."""
        if not self.has_change_permission(request):
            raise PermissionDenied
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        result = client.set_profile()
        if not result.ok:
            text = f"Facebook did not take the menu ({result.error}). Check the Page access token."
            self.message_user(request, text, messages.ERROR)
        elif settings.PROVIDER_MESSENGER != "live":
            text = "Nothing was sent to Facebook: this server is not set to live."
            self.message_user(request, text, messages.WARNING)
        else:
            activity.log("messenger.page_menu_set", request=request)
            self.message_user(request, "The Page now has the Get Started button and the menu.")
        return redirect("admin:messenger_messengersettings_changelist")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if form.changed_data:
            activity.log("settings.changed", request=request, obj=obj, fields=form.changed_data)


@admin.register(MessengerThread)
class MessengerThreadAdmin(ModelAdmin):
    """People who have written to the Page. Replies are written in the Page inbox, not here."""

    list_display = ("who", "waiting", "tester", "stopped", "quiet", "last_in_at")
    list_filter = ("needs_person", "tester", "stopped")
    search_fields = ("psid", "session__phone", "session__email")
    fields = ("who", "tester", "waiting", "stopped", "quiet", "lead", "transcript", "last_in_at")
    readonly_fields = fields  # testers are picked from the list, with password and code
    actions = ("make_tester", "drop_tester", "answer_again")

    def has_add_permission(self, request):
        return False

    @admin.display(description="Person", ordering="pk")
    def who(self, thread):
        return str(thread)

    @admin.display(description="Waiting for a person", boolean=True, ordering="needs_person")
    def waiting(self, thread):
        return thread.needs_person

    @admin.display(description="Portal quiet until", ordering="paused_until")
    def quiet(self, thread):
        if not thread.paused_until or thread.paused_until <= timezone.now():
            return "-"
        return timezone.localtime(thread.paused_until).strftime("%a %d %b, %H:%M %Z")

    @admin.display(description="Lead")
    def lead(self, thread):
        lead = thread.session_id and Lead.objects.filter(chat_session=thread.session_id).first()
        if not lead:
            return "None yet"
        url = reverse("admin:leads_lead_change", args=[lead.pk])
        return format_html('<a href="{}">Open the lead</a>', url)

    @admin.display(description="Latest chat")
    def transcript(self, thread):
        if thread.session is None:
            return "-"
        return format_html_join(
            "",
            "<p><strong>{}:</strong> {}</p>",
            (
                ("Portal" if line.role == "bot" else "Customer", line.text)
                for line in thread.session.messages.order_by("n")
            ),
        )

    def has_make_tester_permission(self, request):
        return request.user.has_perm(MAY_PICK_TESTERS)

    @admin.action(description="Mark as tester", permissions=["make_tester"])
    def make_tester(self, request, queryset):
        """Asks for the password and code first, and mails the owner, as the test list does."""
        confirmed = "apply" in request.POST
        form = TesterForm(request, request.POST if confirmed else None)
        if confirmed and form.is_valid():
            who = ", ".join(str(thread) for thread in queryset)
            self._set(request, queryset, "messenger.tester_added", tester=True)
            tell_owner(
                "Portal: Messenger tester added",
                f"{request.user.email} marked {who} as a tester: the portal answers them "
                "even in test mode.",
            )
            return None
        context = {
            **self.admin_site.each_context(request),
            "title": "Mark as tester",
            "opts": self.model._meta,
            "form": form,
            "threads": queryset,
        }
        return TemplateResponse(request, "admin/messenger/make_tester.html", context)

    @admin.action(description="Remove from testers", permissions=["change"])
    def drop_tester(self, request, queryset):
        self._set(request, queryset, "messenger.tester_removed", tester=False)

    @admin.action(description="Let the portal answer them again", permissions=["change"])
    def answer_again(self, request, queryset):
        # Not `stopped`: somebody who asked us to stop starts again only by asking.
        self._set(
            request,
            queryset,
            "messenger.resumed",
            paused_until=None,
            needs_person=False,
            person_told_at=None,
            pending={},
        )

    def _set(self, request, queryset, verb, **changes):
        for thread in queryset:
            MessengerThread.objects.filter(pk=thread.pk).update(**changes)
            activity.log(verb, request=request, obj=thread)
        self.message_user(request, "Saved.")

    def save_model(self, request, obj, form, change):
        """Nothing on the page is editable, and saving must not undo what a job just wrote."""

    # Deleting a person takes their transcripts with them. The lead and contact are deleted on
    # their own screens: they are the business's record of a request.

    def delete_model(self, request, obj):
        self._forget(request, [obj])
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        # The people are found first: a search by phone finds nobody once the chats are gone.
        threads = list(queryset)
        self._forget(request, threads)
        found = MessengerThread.objects.filter(pk__in=[thread.pk for thread in threads])
        super().delete_queryset(request, found)

    def _forget(self, request, threads):
        links = MessengerThread.sessions.through.objects.filter(messengerthread__in=threads)
        ChatSession.objects.filter(pk__in=links.values("chatsession_id")).delete()
        for thread in threads:
            activity.log("messenger.person_deleted", request=request, obj=thread)
