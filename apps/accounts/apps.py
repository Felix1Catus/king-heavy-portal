from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    verbose_name = "People"

    def ready(self):
        from auditlog.registry import auditlog

        from .models import User
        from .roles import sync_roles

        post_migrate.connect(sync_roles)  # no sender: see sync_roles
        auditlog.register(
            User,
            exclude_fields=["password", "last_login"],
            m2m_fields={"groups", "user_permissions"},
        )
