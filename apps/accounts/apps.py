from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    name = "apps.accounts"

    def ready(self):
        from .roles import sync_roles

        post_migrate.connect(sync_roles)  # no sender: see sync_roles
