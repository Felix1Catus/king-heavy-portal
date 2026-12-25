from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    verbose_name = "People"

    def ready(self):
        from allauth.mfa.signals import authenticator_added
        from auditlog.registry import auditlog

        from . import signals
        from .models import User
        from .roles import sync_roles

        authenticator_added.connect(signals.authenticator_added)

        post_migrate.connect(sync_roles)  # no sender: see sync_roles
        auditlog.register(
            User,
            exclude_fields=["password", "last_login"],
            m2m_fields={"groups", "user_permissions"},
        )
