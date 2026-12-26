from django.apps import AppConfig


class InspectionsConfig(AppConfig):
    name = "apps.inspections"
    verbose_name = "Equipment returns"

    def ready(self):
        from auditlog.registry import auditlog

        from .models import AttachmentUnit, Unit

        auditlog.register(Unit)
        auditlog.register(AttachmentUnit)
