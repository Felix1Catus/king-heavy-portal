"""A11: /healthz/backup, the heartbeat that backup.sh leaves, and the nightly encrypted dump."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import namedtuple
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from dbbackup import settings as dbbackup_settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.utils import timezone

from apps.core import jobs, tasks, views
from apps.core.models import Heartbeat

Disk = namedtuple("Disk", "total used free")


# /healthz/backup


@pytest.fixture
def healthy(db, settings):
    """Everything in order; each test then spoils one thing. Returns what it may spoil."""
    settings.BACKUP_CHECK = True
    now = timezone.now()
    state = {"archiver": (now - timedelta(minutes=4), None), "disk": Disk(100, 40, 60)}
    Heartbeat.objects.create(name="basebackup", at=now - timedelta(hours=25))
    with (
        mock.patch.object(views, "archiver", side_effect=lambda: state["archiver"]),
        mock.patch.object(views.shutil, "disk_usage", side_effect=lambda path: state["disk"]),
    ):
        yield state


def answer(client):
    response = client.get("/healthz/backup")
    return response.status_code, response.content


def test_backups_in_order(healthy, client):
    assert answer(client) == (200, b"ok")


def test_the_server_must_say_that_it_takes_backups(healthy, client, settings):
    settings.BACKUP_CHECK = False
    assert answer(client) == (503, b"fail")


@pytest.mark.parametrize(
    ("archived", "failed", "why"),
    [
        (4, 3, "the last attempt to archive WAL failed"),
        (None, 3, "the last attempt to archive WAL failed"),
        (None, None, "no WAL archived in 20 minutes"),
        (21, None, "no WAL archived in 20 minutes"),
        (21, 25, "no WAL archived in 20 minutes"),
    ],
)
def test_wal_archiving_that_is_not_working(healthy, client, caplog, archived, failed, why):
    ago = [None if m is None else timezone.now() - timedelta(minutes=m) for m in (archived, failed)]
    healthy["archiver"] = tuple(ago)
    assert answer(client) == (503, b"fail")
    assert why in caplog.text


def test_a_failure_that_archiving_has_since_got_past_is_forgotten(healthy, client):
    now = timezone.now()
    healthy["archiver"] = (now - timedelta(minutes=2), now - timedelta(minutes=3))
    assert answer(client) == (200, b"ok")


@pytest.mark.parametrize("age", [timedelta(hours=26, minutes=1), None], ids=["old", "never"])
def test_a_base_backup_that_is_old_or_missing(healthy, client, caplog, age):
    Heartbeat.objects.filter(name="basebackup").delete()
    if age:
        Heartbeat.objects.create(name="basebackup", at=timezone.now() - age)
    assert answer(client) == (503, b"fail")
    assert "no base backup in 26 hours" in caplog.text


def test_a_full_disk(healthy, client, caplog):
    healthy["disk"] = Disk(100, 85, 15)
    assert answer(client) == (200, b"ok")
    healthy["disk"] = Disk(100, 86, 14)
    assert answer(client) == (503, b"fail")
    assert "over 85% full" in caplog.text


@pytest.mark.django_db
def test_no_database_is_a_failure_not_an_error(client, settings):
    settings.BACKUP_CHECK = True
    with mock.patch.object(connection, "cursor", side_effect=OperationalError("password x")):
        assert answer(client) == (503, b"fail")


@pytest.mark.django_db
def test_the_apps_database_role_reads_the_archiver():
    """The real query, unmocked. Nothing archives here, so both times may be empty."""
    assert len(views.archiver()) == 2


@pytest.mark.django_db
def test_the_heartbeat_command_that_backup_sh_runs():
    Heartbeat.objects.create(name="basebackup", at=timezone.now() - timedelta(days=3))
    call_command("heartbeat", "basebackup")
    assert Heartbeat.objects.get(name="basebackup").at > timezone.now() - timedelta(minutes=1)
    with pytest.raises(CommandError):
        call_command("heartbeat", "worker-rt")  # a worker's own heartbeat is not to be faked


# The nightly dump

MARKER = "dump-marker@example.com"


def gpg(home, *args, **kwargs):
    command = [shutil.which("gpg"), "--homedir", str(home), "--batch", "--quiet", *args]
    return subprocess.run(command, capture_output=True, check=True, timeout=60, **kwargs)  # noqa: S603


@pytest.fixture(scope="module")
def keyring():
    """A throwaway key pair made the way the owner's is: the server gets the public half only."""
    root = Path(tempfile.mkdtemp(prefix="gpg-"))  # short: gpg-agent's socket path has a limit
    owner, server = root / "owner", root / "server"
    owner.mkdir(mode=0o700)
    server.mkdir(mode=0o700)
    gpg(owner, "--passphrase", "", "--quick-gen-key", "Backups <backups@example.com>", "default")
    listing = gpg(owner, "--with-colons", "--list-keys").stdout.decode()
    fingerprint = re.search(r"^fpr:{9}([0-9A-F]{40}):", listing, re.M)[1]
    gpg(server, "--import", input=gpg(owner, "--armor", "--export").stdout)
    yield owner, server, fingerprint
    for home in (owner, server):
        stop = [shutil.which("gpgconf"), "--homedir", str(home), "--kill", "all"]
        subprocess.run(stop, check=False, timeout=60)  # noqa: S603
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def bucket(tmp_path, keyring, settings, monkeypatch):
    """A directory standing in for DUMP_BUCKET, and the server's keyring (public key only)."""
    _, server, fingerprint = keyring
    directory = tmp_path / "dumps"
    directory.mkdir()
    settings.DUMP_BUCKET = "a-bucket"
    settings.DBBACKUP_GPG_RECIPIENT = fingerprint
    monkeypatch.setenv("GNUPGHOME", str(server))
    # dbbackup copies these out of the Django settings when it is imported.
    monkeypatch.setattr(dbbackup_settings, "GPG_RECIPIENT", fingerprint)
    monkeypatch.setattr(dbbackup_settings, "STORAGE", "django.core.files.storage.FileSystemStorage")
    monkeypatch.setattr(dbbackup_settings, "STORAGE_OPTIONS", {"location": str(directory)})
    return directory


def pg_dump_can_dump_this_server():
    found = shutil.which("pg_dump")
    if not found:
        return False
    version = subprocess.check_output([found, "--version"], text=True)  # noqa: S603
    return int(re.search(r"\) (\d+)", version)[1]) >= connection.pg_version // 10000


def run_backup(run_jobs):
    jobs.defer(tasks.backup, timestamp=0)
    run_jobs()
    with connection.cursor() as cursor:
        cursor.execute("SELECT status FROM procrastinate_jobs WHERE task_name = 'core.backup'")
        return [status for (status,) in cursor.fetchall()]


def test_the_dump_is_encrypted_to_the_owners_key(run_jobs, bucket, keyring, make_user):
    if not pg_dump_can_dump_this_server():
        if os.environ.get("CI"):  # a skip there would mean this is never checked
            pytest.fail("CI needs a pg_dump as new as its database server")
        pytest.skip("needs a pg_dump as new as the database server")
    owner, server, _ = keyring
    make_user("Staff", MARKER)

    assert run_backup(run_jobs) == ["succeeded"]

    # The dump, and dbbackup's note of how it was made, which holds no data.
    dump, note = sorted(bucket.iterdir())
    assert re.fullmatch(r"default-portal-[0-9-]+\.psql\.bin\.gpg", dump.name), dump.name
    assert note.name == f"{dump.name}.metadata"
    assert set(json.loads(note.read_text())) == {"engine", "connector"}
    assert MARKER.encode() not in dump.read_bytes()
    with pytest.raises(subprocess.CalledProcessError):
        gpg(server, "--decrypt", str(dump))  # the server cannot read what it wrote
    assert gpg(owner, "--decrypt", str(dump)).stdout.startswith(b"PGDMP")


def test_no_recipient_no_dump(run_jobs, bucket, settings):
    settings.DBBACKUP_GPG_RECIPIENT = ""
    assert run_backup(run_jobs) == ["failed"]
    assert not list(bucket.iterdir())


def test_no_bucket_no_dump(run_jobs, bucket, settings):
    settings.DUMP_BUCKET = ""
    with mock.patch.object(tasks, "call_command") as command:
        assert run_backup(run_jobs) == ["succeeded"]
    assert not command.called


def test_the_dump_is_deferred_daily_while_the_business_is_closed():
    (periodic,) = [
        p
        for (name, _), p in tasks.app.periodic_registry.periodic_tasks.items()
        if name == "core.backup"
    ]
    assert periodic.cron == "0 7 * * *"
