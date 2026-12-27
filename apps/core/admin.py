"""The staff shell: header badge, settings, keys and test list, logs and the background jobs."""

import logging

from auditlog.admin import LogEntryAdmin
from auditlog.models import LogEntry
from django.apps import apps
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import models, transaction
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.html import format_html
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.generic import FormView
from procrastinate.contrib.django import app
from procrastinate.contrib.django.admin import ProcrastinateJobAdmin
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob
from procrastinate.exceptions import ConnectorException
from unfold.admin import ModelAdmin, TabularInline
from unfold.views import UnfoldModelAdminViewMixin

from apps.accounts.models import User

from . import activity, secrets
from .connect import ConnectView
from .forms import SecretForm, TestAddressForm, TestModeForm
from .models import ActivityEvent, Secret, SiteSettings, TestAddress

logger = logging.getLogger(__name__)

admin.site.index_title = "Home"


def environment(request):
    """Unfold's header badge: never silent about test mode, a pause or a fake provider."""
    row = SiteSettings.load()
    flags = [
        label
        for label, shown in (
            ("SENDING PAUSED", row.sending_paused),
            ("TEST MODE", row.test_mode or settings.FORCE_TEST_MODE),
            ("SMS: FAKE", settings.PROVIDER_SMS == "fake"),
            ("EMAIL: FAKE", settings.PROVIDER_EMAIL == "fake"),
        )
        if shown
    ]
    # apps.get_model, because core knows nothing of leads otherwise.
    failed = apps.get_model("leads", "Alert").recent_failures().exists()
    if failed:
        flags.insert(0, "ALERTS FAILED")
    if not flags:
        return None
    return [" · ".join(flags), "danger" if row.sending_paused or failed else "warning"]


def tell_owner(subject, message):
    """Mail the owner once the change is saved. Mail trouble does not undo the change."""
    owners = list(
        User.objects.filter(is_superuser=True, is_active=True).values_list("email", flat=True)
    )

    def send():
        try:
            send_mail(subject, message, None, owners)
        except Exception as error:  # the text of a mail error can hold addresses
            logger.error("mail to the owner failed: %s", type(error).__name__)

    transaction.on_commit(send)


@admin.register(SiteSettings)
class SiteSettingsAdmin(ModelAdmin):
    """The one row. Test mode is not on this form: it has its own page, for the owner."""

    fieldsets = (
        (
            "Company",
            {
                "fields": (
                    "legal_name",
                    "ein",
                    "postal_address",
                    "office_phone",
                    "business_tz",
                    "business_open",
                    "business_close",
                )
            },
        ),
        ("Safety", {"fields": ("test_mode_status", "sending_paused", "paused_reason")}),
        (
            "Lead alerts",
            {
                "fields": (
                    "alert_main_number",
                    "alert_main_number_tested_at",
                    "alert_extra_emails",
                    "partial_lead_minutes",
                    "alert_bundle_over_per_hour",
                    "follow_up_reminder_minutes",
                )
            },
        ),
        (
            "Sending",
            {
                "fields": (
                    "sms_from_alerts",
                    "sms_from_marketing",
                    "twilio_service_alerts",
                    "twilio_service_marketing",
                    "marketing_sms_enabled",
                    "email_from_alerts",
                    "email_from_marketing",
                    "email_reply_domain",
                    "sms_per_second",
                    "email_per_second",
                    "sms_segment_cost",
                )
            },
        ),
        (
            "Limits",
            {
                "fields": (
                    "marketing_start",
                    "marketing_end",
                    "marketing_cap_24h",
                    "marketing_cap_30d",
                    "visitor_per_address_day",
                    "visitor_per_hour",
                )
            },
        ),
        (
            "Website and records",
            {
                "fields": (
                    "frame_ancestors",
                    "privacy_url",
                    "terms_url",
                    "turnstile_site_key",
                    "chat_retention_months",
                    "consent_retention_years",
                )
            },
        ),
    )
    readonly_fields = ("test_mode_status", "alert_main_number_tested_at")

    @admin.display(description="Test mode")
    def test_mode_status(self, row):
        if settings.FORCE_TEST_MODE:
            state = "On (forced by this server)"
        else:
            state = "On" if row.test_mode else "Off"
        url = reverse("admin:core_sitesettings_test_mode")
        return format_html('{}. <a href="{}">The owner changes it here</a>.', state, url)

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

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if isinstance(db_field, models.URLField):
            kwargs["assume_scheme"] = "https"  # an address typed without one
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def get_urls(self):
        view = TestModeView.as_view(model_admin=self)
        connect = ConnectView.as_view(model_admin=self)
        return [
            path(
                "connect/",
                self.admin_site.admin_view(connect),
                name="core_sitesettings_connect",
            ),
            path(
                "test-mode/",
                self.admin_site.admin_view(view),
                name="core_sitesettings_test_mode",
            ),
            *super().get_urls(),
        ]

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_permission(request):
            raise PermissionDenied
        return redirect("admin:core_sitesettings_change", SiteSettings.load().pk)

    def save_model(self, request, obj, form, change):
        # Only what was edited is written, so this form can never write test_mode back.
        obj.save(update_fields=form.changed_data)
        if form.changed_data:
            activity.log("settings.changed", request=request, obj=obj, fields=form.changed_data)


@method_decorator(sensitive_post_parameters("password", "code"), name="dispatch")
class TestModeView(UnfoldModelAdminViewMixin, FormView):
    title = "Test mode"
    permission_required = "accounts.disable_test_mode"
    template_name = "admin/core/test_mode.html"
    form_class = TestModeForm

    def get_initial(self):
        return {"test_mode": SiteSettings.load().test_mode}

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.request = self.request
        return form

    def get_context_data(self, **kwargs):
        return super().get_context_data(forced=settings.FORCE_TEST_MODE, **kwargs)

    def form_valid(self, form):
        on = form.cleaned_data["test_mode"]
        row = SiteSettings.load()
        if row.test_mode != on:
            row.test_mode = on
            row.save(update_fields=["test_mode"])
            word = "on" if on else "off"
            activity.log(f"test_mode.{word}", request=self.request, obj=row)
            tell_owner(
                f"Portal: test mode turned {word}",
                f"{self.request.user.email} turned test mode {word}.",
            )
        return redirect("admin:core_sitesettings_change", row.pk)


@admin.register(TestAddress)
class TestAddressAdmin(ModelAdmin):
    """Adding and changing lift a safeguard: owner, password and code. Removing does not."""

    form = TestAddressForm
    list_display = ("address", "channel", "label")
    list_filter = ("channel",)
    search_fields = ("address", "label")

    def _may_read(self, request):
        return request.user.has_perm("accounts.manage_settings") or request.user.has_perm(
            "accounts.disable_test_mode"
        )

    def has_module_permission(self, request):
        return self._may_read(request)

    def has_view_permission(self, request, obj=None):
        return self._may_read(request)

    def has_add_permission(self, request):
        return request.user.has_perm("accounts.disable_test_mode")

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("accounts.disable_test_mode")

    def has_delete_permission(self, request, obj=None):
        return self._may_read(request)

    def get_fields(self, request, obj=None):
        fields = ["channel", "address", "label"]
        if self.has_change_permission(request):
            fields += ["password", "code"]
        return fields

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        return type(form.__name__, (form,), {"request": request})

    def _record(self, request, what, entry):
        activity.log(
            f"testaddress.{what}",
            request=request,
            obj=entry,
            channel=entry.channel,
            address=entry.address,
        )
        tell_owner(
            f"Portal: test list entry {what}",
            f"{request.user.email} {what} {entry.channel} {entry.address} on the test list.",
        )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        self._record(request, "changed" if change else "added", obj)

    def delete_model(self, request, obj):
        self._record(request, "removed", obj)  # before its id goes
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for entry in queryset:
            self._record(request, "removed", entry)
        super().delete_queryset(request, queryset)


def _google_ads_url():
    return settings.PUBLIC_BASE_URL + reverse("hooks:google_ads_lead_form")


@admin.register(Secret)
class SecretAdmin(ModelAdmin):
    """Provider connections. A key can be saved, replaced or removed, never read."""

    form = SecretForm
    list_display = ("name_shown", "saved")
    list_before_template = "admin/core/secret/google_ads.html"
    change_form_before_template = "admin/core/secret/google_ads.html"

    def changelist_view(self, request, extra_context=None):
        extra_context = {**(extra_context or {}), "google_ads_url": _google_ads_url()}
        return super().changelist_view(request, extra_context)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = {**(extra_context or {}), "google_ads_url": _google_ads_url()}
        return super().changeform_view(request, object_id, form_url, extra_context)

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        return type(form.__name__, (form,), {"request": request})

    def has_module_permission(self, request):
        return request.user.has_perm("accounts.manage_secrets")

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("accounts.manage_secrets")

    def has_add_permission(self, request):
        return request.user.has_perm("accounts.manage_secrets")

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("accounts.manage_secrets")

    def has_delete_permission(self, request, obj=None):
        return request.user.has_perm("accounts.manage_secrets")

    def get_fields(self, request, obj=None):
        return ["name", "saved", "value"] if obj else ["name", "value"]

    def get_readonly_fields(self, request, obj=None):
        return ["name", "saved"] if obj else []

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("updated_by")

    @admin.display(description="Key", ordering="name")
    def name_shown(self, secret):
        return secret.get_name_display()

    @admin.display(description="Saved")
    def saved(self, secret):
        when = timezone.localtime(secret.updated_at).strftime("%Y-%m-%d %H:%M %Z")
        return f"on {when} by {secret.updated_by or 'someone since removed'}"

    @sensitive_variables()
    def save_model(self, request, obj, form, change):
        obj.ciphertext = secrets.encrypt(form.cleaned_data["value"])
        obj.updated_by = request.user
        obj.save()
        activity.log("secret.set", request=request, obj=obj, name=obj.name)

    def delete_model(self, request, obj):
        activity.log("secret.removed", request=request, obj=obj, name=obj.name)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for secret in queryset:
            activity.log("secret.removed", request=request, obj=secret, name=secret.name)
        super().delete_queryset(request, queryset)


class ReadOnly:
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ActivityEvent)
class ActivityEventAdmin(ReadOnly, ModelAdmin):
    list_display = ("ts", "actor", "verb", "object_type", "object_id", "ip")
    list_filter = ("verb",)
    list_select_related = ("actor",)
    search_fields = ("verb", "actor__email")


admin.site.unregister(LogEntry)
admin.site.unregister(ProcrastinateJob)


@admin.register(LogEntry)
class AuditLogAdmin(LogEntryAdmin, ModelAdmin):
    pass


class JobEventInline(ReadOnly, TabularInline):
    model = ProcrastinateEvent
    fields = ("type", "at")
    extra = 0

    def has_view_permission(self, request, obj=None):
        return True  # whoever may see the job


@admin.register(ProcrastinateJob)
class JobAdmin(ProcrastinateJobAdmin, ModelAdmin):
    """Failed jobs can be retried. Job arguments are record ids only."""

    inlines = [JobEventInline]
    actions = ["retry"]

    def has_retry_permission(self, request):
        return request.user.has_perm("accounts.manage_settings")

    @admin.action(description="Retry the failed jobs", permissions=["retry"])
    def retry(self, request, queryset):
        retried = 0
        for job in queryset.filter(status="failed"):
            try:
                app.job_manager.retry_job_by_id(job.id, retry_at=timezone.now())
            except ConnectorException:
                self.message_user(
                    request, f"Job {job.id} could not be retried.", level=messages.ERROR
                )
                continue
            activity.log("job.retried", request=request, obj=job, task=job.task_name)
            retried += 1
        self.message_user(request, f"{retried} failed job(s) queued again.")
