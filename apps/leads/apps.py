from django.apps import AppConfig


class LeadsConfig(AppConfig):
    name = "apps.leads"

    def ready(self):
        from auditlog.registry import auditlog

        from apps.messaging import signals

        from . import alerts
        from .models import Lead

        auditlog.register(Lead, m2m_fields={"attachments"})
        signals.settled.connect(alerts.settled, dispatch_uid="leads.alerts")
