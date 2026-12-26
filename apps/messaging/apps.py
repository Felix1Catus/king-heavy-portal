from django.apps import AppConfig


class MessagingConfig(AppConfig):
    name = "apps.messaging"

    def ready(self):
        from auditlog.registry import auditlog

        from apps.consent import confirmations
        from apps.consent import signals as consent_signals

        from . import blocking, campaigns, reconcile, signals
        from .models import Campaign, Template

        auditlog.register(Template)
        auditlog.register(Campaign)
        consent_signals.withdrawn.connect(blocking.block_waiting, dispatch_uid="messaging.block")
        signals.settled.connect(confirmations.settled, dispatch_uid="consent.confirmations")
        signals.settled.connect(campaigns.settled, dispatch_uid="campaigns.settled")
        signals.replied.connect(campaigns.replied, dispatch_uid="campaigns.replied")
        consent_signals.withdrawn.connect(campaigns.withdrawn, dispatch_uid="campaigns.withdrawn")
        consent_signals.lifted.connect(reconcile.lifted, dispatch_uid="messaging.unsuppress")
