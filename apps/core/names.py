"""Plain names for screens whose own names are a developer's.

Set on the loaded classes, not in their Meta: no migration is made of it, and permissions keep their
codenames.
"""

from django.apps import apps

APPS = {
    "account": "Sign-in",
    "auditlog": "Change history",
    "auth": "Roles",
    "core": "Portal",
    "mfa": "Two-factor sign-in",
    "procrastinate": "Background jobs",
    "taggit": "Tags",
}
MODELS = {
    "accounts.User": ("person", "people"),
    "catalog.Equipment": ("machine", "machines"),
    "consent.Suppression": ("do-not-contact entry", "do not contact"),
    "contacts.Group": ("group", "groups"),
    "core.TestAddress": ("test address", "test addresses"),
    "imports.ImportBatch": ("import", "past imports"),
    "auth.Group": ("role", "roles"),
    "account.EmailAddress": ("sign-in address", "sign-in addresses"),
    "mfa.Authenticator": ("authenticator app", "authenticator apps"),
    "auditlog.LogEntry": ("change", "change history"),
    "consent.ConsentEvent": ("consent event", "consent history"),
    "core.SiteSettings": ("company settings", "company settings"),
    "procrastinate.ProcrastinateJob": ("background job", "background jobs"),
    "procrastinate.ProcrastinateEvent": ("job step", "job steps"),
}


def rename():
    for label, name in APPS.items():
        apps.get_app_config(label).verbose_name = name
    for label, (one, many) in MODELS.items():
        options = apps.get_model(label)._meta
        options.verbose_name, options.verbose_name_plural = one, many
