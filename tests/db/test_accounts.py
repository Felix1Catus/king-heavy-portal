"""S2: the custom user is in the first migration and works by email."""

from io import StringIO

import pytest
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import IntegrityError

from apps.accounts.models import User

pytestmark = pytest.mark.django_db


def test_createsuperuser_takes_an_email(monkeypatch):
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", "correct-horse-battery")
    call_command("createsuperuser", "--noinput", email="Owner@Example.com", stdout=StringIO())
    user = User.objects.get()
    assert user.email == "owner@example.com"
    assert user.is_staff
    assert user.is_superuser
    assert user.check_password("correct-horse-battery")
    assert User.objects.get_by_natural_key("OWNER@example.COM") == user


def test_create_user_is_not_staff_and_needs_an_email():
    user = User.objects.create_user(" Staff@Example.com ")
    assert (user.email, user.is_staff, user.is_superuser) == ("staff@example.com", False, False)
    assert not user.has_usable_password()
    with pytest.raises(ValueError, match="email address is required"):
        User.objects.create_user("")


def test_two_users_cannot_differ_only_by_case():
    User.objects.create_user("a@example.com")
    User.objects.create_user("b@example.com")
    # update() skips save(), so only the database constraint can stop this.
    with pytest.raises(IntegrityError, match="user_email_ci_unique"):
        User.objects.filter(email="b@example.com").update(email="A@example.com")


def test_the_seven_custom_permissions_exist():
    custom = {
        "run_import",
        "send_campaign",
        "publish_flow",
        "manage_settings",
        "manage_secrets",
        "custom_recipient",
        "disable_test_mode",
    }
    found = Permission.objects.filter(content_type__app_label="accounts", codename__in=custom)
    assert set(found.values_list("codename", flat=True)) == custom


def test_checks_are_clean_and_no_migration_is_missing():
    out = StringIO()
    call_command("check", stdout=out, stderr=out)  # auth.E002 would be an error here
    assert "auth." not in out.getvalue()
    call_command("makemigrations", check_changes=True, dry_run=True, stdout=out)
