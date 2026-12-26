"""A4: the groups hold what the implementation plan's role table says, and nothing more."""

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import DEFAULT_DB_ALIAS

from apps.accounts.roles import PERMISSIONS, sync_roles

pytestmark = pytest.mark.django_db


def held(name):
    permissions = Group.objects.get(name=name).permissions.select_related("content_type")
    return {f"{p.content_type.app_label}.{p.codename}" for p in permissions}


@pytest.mark.parametrize("role", ["Admin", "Manager", "Staff", "Driver"])
def test_each_group_holds_exactly_its_list(role):
    assert held(role) == set(PERMISSIONS[role])  # also catches a misspelt or missing permission


@pytest.mark.parametrize(
    ("action", "who"),
    [
        ("accounts.add_user", {"Admin"}),
        ("accounts.change_user", {"Admin"}),
        ("accounts.manage_settings", {"Admin"}),
        ("accounts.manage_secrets", {"Admin"}),
        ("accounts.custom_recipient", {"Admin"}),
        ("accounts.run_import", {"Admin", "Manager"}),
        ("accounts.send_campaign", {"Admin", "Manager"}),
        ("accounts.publish_flow", {"Admin", "Manager"}),
        ("accounts.disable_test_mode", set()),
    ],
)
def test_the_role_table(make_user, action, who):
    for role in ("Admin", "Manager", "Staff", "Driver"):
        assert make_user(role).has_perm(action) is (role in who), role
    assert make_user("owner").has_perm(action)


def test_syncing_again_removes_anything_added_by_hand():
    group = Group.objects.get(name="Staff")
    group.permissions.add(Permission.objects.get(codename="disable_test_mode"))
    sync_roles(using=DEFAULT_DB_ALIAS)
    assert held("Staff") == set(PERMISSIONS["Staff"])
