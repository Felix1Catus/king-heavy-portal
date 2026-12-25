from django.apps import AppConfig


class ContactsConfig(AppConfig):
    name = "apps.contacts"

    def ready(self):
        from auditlog.registry import auditlog

        from .models import Contact, ContactMethod

        auditlog.register(Contact)
        auditlog.register(ContactMethod)
