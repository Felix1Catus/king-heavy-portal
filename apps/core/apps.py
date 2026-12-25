from django.apps import AppConfig
from django.contrib.auth.signals import user_logged_in


class CoreConfig(AppConfig):
    name = "apps.core"
    verbose_name = "Portal"

    def ready(self):
        from auditlog.registry import auditlog

        from .activity import record_login
        from .models import SiteSettings
        from .names import rename

        rename()
        user_logged_in.connect(record_login)
        auditlog.register(SiteSettings)  # never Secret
