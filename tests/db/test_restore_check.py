"""A12: manage.py restore_check, what the restore drill runs on a restored database."""

import re
from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.core import secrets
from apps.core.management.commands import restore_check
from apps.core.models import ActivityEvent, Heartbeat, Secret

pytestmark = pytest.mark.django_db

VALUE = "postmark-token-value-never-printed"


@pytest.fixture
def restored(make_user, settings):
    """A little of what a restored copy holds: a person, what they did, a saved key."""
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    make_user("Staff", "someone@example.com")
    Secret.objects.create(name="postmark_server_token", ciphertext=secrets.encrypt(VALUE))
    ActivityEvent.objects.create(verb="login")
    Heartbeat.objects.create(name="rt", at=timezone.now() - timedelta(minutes=42))
    Heartbeat.objects.create(name="basebackup", at=timezone.now())  # not the data's age


def check():
    out = StringIO()
    call_command("restore_check", stdout=out)
    return out.getvalue()


def test_counts_ages_and_a_secret_that_decrypts(restored):
    out = check()
    assert re.search(r"^ +1  accounts\.User$", out, re.M)
    assert re.search(r"^ +1  core\.Secret$", out, re.M)
    assert re.search(r"^Newest activity: .* UTC, 0 min ago$", out, re.M)
    assert re.search(r"^Newest worker heartbeat: .* UTC, 42 min ago$", out, re.M)
    assert "open every saved provider key: postmark_server_token." in out
    assert VALUE not in out
    assert "someone@example.com" not in out


def test_the_wrong_field_keys(restored, settings):
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    with pytest.raises(CommandError, match="do not open the saved postmark_server_token"):
        check()


def test_nothing_saved_proves_nothing_about_the_keys(restored):
    Secret.objects.all().delete()
    with pytest.raises(CommandError, match="No provider key is saved"):
        check()


def test_it_waits_for_the_replay_to_end(restored):
    assert restore_check.in_recovery() is False  # the real query
    with (
        mock.patch.object(restore_check, "in_recovery", return_value=True),
        pytest.raises(CommandError, match="still replaying WAL"),
    ):
        check()
