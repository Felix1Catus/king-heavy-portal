from django.apps import AppConfig


class CatalogConfig(AppConfig):
    name = "apps.catalog"

    def ready(self):
        from auditlog.registry import auditlog

        from .models import Attachment, DeliveryZone, Equipment, Price, ZipCode

        auditlog.register(Equipment, m2m_fields={"attachments"})
        for model in (Attachment, Price, DeliveryZone, ZipCode):
            auditlog.register(model)
