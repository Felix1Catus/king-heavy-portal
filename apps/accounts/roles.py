"""The three staff roles of the implementation plan, and Driver, as Django groups (backend.md
sections 2 and 7).

Each later task that adds a model adds that model's permissions here. `disable_test_mode` is never
listed: only the owner, a superuser, turns test mode off or changes the test list.
"""

from django.contrib.auth.models import Group, Permission
from django.db.models import Q

ADMIN, MANAGER, STAFF, DRIVER = "Admin", "Manager", "Staff", "Driver"
STAFF_ROLES = (ADMIN, MANAGER, STAFF)  # these open the staff screens
ROLE_NAMES = (*STAFF_ROLES, DRIVER)


def _model(label, *actions):
    app_label, model = label.split(".")
    return [f"{app_label}.{action}_{model}" for action in actions]


_MANAGER = [
    "accounts.run_import",
    "accounts.send_campaign",
    "accounts.publish_flow",
    "messenger.change_messengerthread",
    # Their own marketing templates; the admin keeps the system and visitor ones for Admins.
    *_model("messaging.template", "view", "add", "change", "delete"),
    *_model("messaging.campaign", "view", "add", "change", "delete"),
]


# Machines and attachments are switched off rather than deleted: flows and leads name them.
_CATALOG = [
    *_model("catalog.equipment", "view", "add", "change"),
    *_model("catalog.attachment", "view", "add", "change"),
    *_model("catalog.price", "view", "add", "change", "delete"),
    *_model("catalog.deliveryzone", "view", "add", "change", "delete"),
    *_model("catalog.zipcode", "view", "change"),
]

_CRUD = ("view", "add", "change", "delete")
# Everyone sees contacts. Managers, who import them, also change them; only Admins delete one.
_CONTACTS_SEEN = [
    *_model("contacts.contact", "view"),
    *_model("contacts.contactmethod", "view"),
    *_model("contacts.group", "view"),
]
_CONTACTS_KEPT = [
    *_model("contacts.contact", "view", "add", "change"),
    *_model("contacts.contactmethod", *_CRUD),
    *_model("contacts.group", *_CRUD),
    *_model("taggit.tag", *_CRUD),
]

# History and opt-outs: read by Managers; an Admin also writes the wording and adds an opt-out.
_CONSENT_SEEN = [
    *_model("consent.consenttext", "view"),
    *_model("consent.consentevent", "view"),
    *_model("consent.suppression", "view"),
]
_CONSENT_KEPT = [
    *_model("consent.consenttext", *_CRUD),
    *_model("consent.consentevent", "view"),
    *_model("consent.suppression", "view", "add"),
]

# A driver fills in return inspections and sees only their own. Staff see them all.
_FILL_IN = ["inspections.add_inspection"]
_INSPECTIONS = [*_FILL_IN, "inspections.view_inspection"]
_REGISTERS = [
    *_model("inspections.unit", "view", "add", "change"),
    *_model("inspections.attachmentunit", "view", "add", "change"),
]

# Everyone works leads; only an Admin deletes one.
_LEADS = [
    *_model("leads.lead", "view", "add", "change"),
    *_model("leads.leadnote", "view", "add"),
    *_model("leads.alert", "view"),  # how each alert to the team went
    *_model("messenger.messengerthread", "view"),
]

# Everyone reads replies and may answer a "no"; nobody edits one.
_REPLIES = _model("messaging.inboundmessage", "view")

# What leads cost and bring in is for Managers and Admins.
_MONEY = [*_model("leads.spend", "view", "add", "change", "delete")]

PERMISSIONS = {
    ADMIN: [
        *_MANAGER,
        "accounts.manage_settings",
        "accounts.manage_secrets",
        "accounts.custom_recipient",
        "accounts.view_user",
        "accounts.add_user",
        "accounts.change_user",
        "auth.view_group",
        "core.view_activityevent",
        "auditlog.view_logentry",
        "procrastinate.view_procrastinatejob",
        *_CATALOG,
        *_INSPECTIONS,
        *_REGISTERS,
        *_CONTACTS_KEPT,
        *_model("contacts.contact", "delete"),
        *_CONSENT_KEPT,
        *_LEADS,
        *_REPLIES,
        *_model("leads.lead", "delete"),
        *_model("messenger.messengerthread", "delete"),  # such as when a person asks
        *_MONEY,
    ],
    MANAGER: [
        *_MANAGER,
        *_INSPECTIONS,
        *_CONTACTS_KEPT,
        *_CONSENT_SEEN,
        *_LEADS,
        *_REPLIES,
        *_MONEY,
    ],
    STAFF: [*_INSPECTIONS, *_CONTACTS_SEEN, *_LEADS, *_REPLIES],
    DRIVER: _FILL_IN,
}


def sync_roles(using, **kwargs):
    """post_migrate receiver: each role's group holds exactly its listed permissions.

    Custom permissions do not exist while migrations run. The signal fires once per app, so the
    last call is the one that finds every permission.
    """
    for name, codes in PERMISSIONS.items():
        group, _ = Group.objects.db_manager(using).get_or_create(name=name)
        wanted = Q(pk__in=[])
        for code in codes:
            app_label, codename = code.split(".")
            wanted |= Q(content_type__app_label=app_label, codename=codename)
        group.permissions.set(Permission.objects.using(using).filter(wanted))


def needs_second_code(user):
    """The owner, Admins and Managers must have an authenticator app."""
    return user.is_superuser or user.groups.filter(name__in=(ADMIN, MANAGER)).exists()
