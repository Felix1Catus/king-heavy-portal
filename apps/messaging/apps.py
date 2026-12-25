from django.apps import AppConfig


class MessagingConfig(AppConfig):
    name = "apps.messaging"

    def ready(self):
        from auditlog.registry import auditlog

        from .models import Template

        auditlog.register(Template)
