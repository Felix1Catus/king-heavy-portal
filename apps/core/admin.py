"""The staff shell: header badge, activity log, audit log and the background jobs."""

from auditlog.admin import LogEntryAdmin
from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import admin, messages
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.admin import ProcrastinateJobAdmin
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob
from procrastinate.exceptions import ConnectorException
from unfold.admin import ModelAdmin, TabularInline

from . import activity
from .models import ActivityEvent, SiteSettings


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
    if not flags:
        return None
    return [" · ".join(flags), "danger" if row.sending_paused else "warning"]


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
