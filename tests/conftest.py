"""Shared fixtures: the job queue, and signed-in users."""

import time
from io import BytesIO
from unittest import mock

import pytest
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import (
    TOTP,
    format_hotp_value,
    generate_totp_secret,
    hotp_value,
)
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from PIL import Image
from procrastinate.contrib.django import app

from apps.accounts.models import User


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    """Uploads go to a folder of the test's own, never into the repository."""
    settings.MEDIA_ROOT = tmp_path / "media"
    return settings.MEDIA_ROOT


def empty_queue():
    with connection.cursor() as cursor:
        cursor.execute(
            "TRUNCATE procrastinate_jobs, procrastinate_events,"
            " procrastinate_periodic_defers, procrastinate_workers RESTART IDENTITY CASCADE"
        )


def run_due_jobs():
    """Run every job that is due, as a worker would, then return.

    Periodic tasks are cleared so that sweeps and heartbeats stay out of tests.
    """
    with (
        mock.patch.dict(app.periodic_registry.periodic_tasks, clear=True),
        app.replace_connector(app.connector.get_worker_connector()) as worker_app,
    ):
        worker_app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)


# A flush skips Procrastinate's tables and drops rows that migrations seeded, hence both.
@pytest.fixture
def clean_queue(transactional_db, django_db_serialized_rollback):
    empty_queue()


@pytest.fixture
def run_jobs(clean_queue):
    """Call it to run every due job (see run_due_jobs)."""
    return run_due_jobs


PASSWORD = "correct-horse-battery-staple"


@pytest.fixture
def make_user(db):
    """make_user("owner" | "Admin" | "Manager" | "Staff" | "Driver") with password PASSWORD."""

    def make(role, email=None):
        email = email or f"{role.lower()}@example.com"
        if role == "owner":
            return User.objects.create_superuser(email, PASSWORD)
        user = User.objects.create_user(email, PASSWORD, is_staff=role != "Driver")
        user.groups.add(Group.objects.get(name=role))
        return user

    return make


def enrol(user):
    """TOTP and recovery codes for `user`, as enrolling gives them. Returns the TOTP secret."""
    secret = generate_totp_secret()
    TOTP.activate(user, secret)
    RecoveryCodes.activate(user)
    return secret


def totp_code(secret):
    return format_hotp_value(hotp_value(secret, int(time.time()) // 30))


@pytest.fixture
def sign_in(client, make_user):
    """sign_in(role): a test client logged in as that role, second code already set up."""

    def sign(role, email=None):
        user = make_user(role, email)
        enrol(user)
        client.force_login(user)
        return user

    return sign


def jpeg(width=40, height=30, *, name="photo.jpg", kind="JPEG", **options):
    """A small real picture, as an upload."""
    out = BytesIO()
    Image.new("RGB", (width, height), "orange").save(out, kind, **options)
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/jpeg")
