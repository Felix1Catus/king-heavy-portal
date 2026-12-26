"""Shared by the alert tests. Made-up people only."""

from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.core.models import SiteSettings
from apps.leads.models import Alert, Lead
from apps.leads.tasks import defer_alert

MAIN = "+19045550100"


def site(**fields):
    """Test mode off, and a main number that has had its test text."""
    SiteSettings.load()
    values = {
        "test_mode": False,
        "alert_main_number": MAIN,
        "alert_main_number_tested_at": timezone.now(),
        **fields,
    }
    SiteSettings.objects.filter(pk=1).update(**values)


def new_lead(**fields):
    """A lead as the chat, the webhook or a person saves it: the row and its alert job."""
    fields = {"name": "Marcus Bell", "phone": "+19045550142", "complete": True, **fields}
    lead = Lead.objects.create(**fields)
    defer_alert(lead.pk)
    return lead


def run_retries(run_jobs):
    """Run everything, making each waiting retry due, until none is left."""
    run_jobs()
    for _ in range(8):
        ProcrastinateJob.objects.filter(status="todo").update(scheduled_at=None)
        run_jobs()


def outcomes(**filters):
    """address -> (status, reason) of the alerts."""
    return {a.address: (a.status, a.reason) for a in Alert.objects.filter(**filters)}
