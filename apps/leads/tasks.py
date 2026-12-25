"""Lead jobs: the alert for a new lead, the sweep that finds any missed, and the reminder."""

import contextlib
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.exceptions import AlreadyEnqueued

from apps.core import jobs
from apps.core.models import SiteSettings


@app.task(name="leads.queue_alerts", queue="alerts")
def queue_alerts(lead_id, news=""):
    """Tell the team about a new lead, or one more thing about a lead they have heard of."""
    from . import alerts  # here, because the chat service imports this module while loading

    if news:
        alerts.alert_again(lead_id, news)
    else:
        alerts.alert_new_lead(lead_id)


def defer_alert(lead_id):
    """Queue the alert inside the caller's transaction."""
    jobs.defer(queue_alerts, opts={"lock": f"alerts:{lead_id}"}, lead_id=lead_id)


@app.periodic(cron="* * * * *")
@app.task(name="leads.sweep_partial_leads", queue="alerts", queueing_lock="sweep_partial_leads")
def sweep_partial_leads(timestamp: int):
    """Alert for unfinished chats once the visitor has stopped, and for any lead missed."""
    from .models import Lead

    quiet = timezone.now() - timedelta(minutes=SiteSettings.load().partial_lead_minutes)
    due = Lead.objects.filter(alert_queued_at=None).filter(
        Q(complete=True)
        | Q(wants_person=True)
        | ~Q(source=Lead.Source.CHAT)
        | Q(chat_session=None)
        | Q(chat_session__last_seen_at__lte=quiet)
    )
    for pk in list(due.values_list("pk", flat=True)):
        with contextlib.suppress(AlreadyEnqueued):
            options = {"lock": f"alerts:{pk}", "queueing_lock": f"alerts:{pk}"}
            jobs.defer(queue_alerts, opts=options, lead_id=pk)


@app.periodic(cron="* * * * *")
@app.task(name="leads.remind_uncontacted", queue="alerts", queueing_lock="remind_uncontacted")
def remind_uncontacted(timestamp: int):
    from . import alerts

    alerts.remind_uncontacted()
