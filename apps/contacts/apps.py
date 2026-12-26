from django.apps import AppConfig


class ContactsConfig(AppConfig):
    name = "apps.contacts"

    def ready(self):
        from auditlog.registry import auditlog

        from apps.consent import signals as consent_signals

        from . import signups
        from .models import Contact, ContactMethod

        auditlog.register(Contact)
        auditlog.register(ContactMethod)
        consent_signals.confirmed.connect(signups.confirmed, dispatch_uid="contacts.signups")
