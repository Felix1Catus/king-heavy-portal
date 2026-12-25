"""A7: provider keys. Encrypted at rest, written and never read back, in no page, log or report."""

import logging

import pytest
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from cryptography.fernet import Fernet, InvalidToken
from django.contrib.admin.models import LogEntry as AdminLogEntry
from django.core import mail
from django.core.management import call_command

from apps.core import activity, secrets
from apps.core.models import ActivityEvent, Secret

KEYS = "/admin/core/secret/"
VALUE = "test-token-4f9a2c71d0b8"  # made up
NAME = "twilio_auth_token"


def save(client, value=VALUE, name=NAME):
    return client.post(f"{KEYS}add/", {"name": name, "value": value})


def everything_written_down():
    """Every record of what happened that the app keeps."""
    records = [
        *LogEntry.objects.values(),
        *AdminLogEntry.objects.values(),
        *ActivityEvent.objects.values(),
    ]
    return str(records)


def test_a_saved_key_is_stored_encrypted_and_reads_back_in_code(client, sign_in):
    admin = sign_in("Admin")
    assert save(client).status_code == 302
    row = Secret.objects.get()
    assert VALUE.encode() not in bytes(row.ciphertext)
    assert secrets.get(NAME) == VALUE
    assert secrets.get("intake_hmac") is None
    assert row.updated_by == admin


def test_the_key_is_in_no_page_record_or_log(client, sign_in, caplog, settings):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="django.db.backends")  # every SQL statement too
    settings.DEBUG = True
    sign_in("Admin")
    responses = [save(client), save(client)]  # the second is refused: it exists already
    row = Secret.objects.get()
    responses.append(client.post(f"{KEYS}{row.pk}/change/", {"value": VALUE + "-new"}))
    pages = ["", "add/", f"{row.pk}/change/", f"{row.pk}/history/", f"{row.pk}/delete/"]
    responses += [client.get(KEYS + page) for page in pages]
    responses += [
        client.get(url)
        for url in ("/admin/", "/admin/core/activityevent/", "/admin/auditlog/logentry/")
    ]
    assert [r.status_code for r in responses] == [302, 200, 302, *[200] * 8]
    ciphertext = bytes(Secret.objects.get().ciphertext).decode()
    for response in responses:
        assert VALUE not in response.content.decode()
        assert ciphertext not in response.content.decode()
    assert VALUE not in everything_written_down()
    assert 'INSERT INTO "core_secret"' in caplog.text  # the statements were captured
    assert VALUE not in caplog.text
    assert secrets.get(NAME) == VALUE + "-new"


def test_saving_and_removing_are_logged_by_name_only(client, sign_in):
    sign_in("Admin")
    save(client)
    row = Secret.objects.get()
    client.post(f"{KEYS}{row.pk}/delete/", {"post": "yes"})
    save(client)
    client.post(
        KEYS,
        {"action": "delete_selected", "_selected_action": [Secret.objects.get().pk], "post": "yes"},
    )
    assert not Secret.objects.exists()
    events = ActivityEvent.objects.exclude(verb="login").order_by("pk")
    assert [(e.verb, e.data) for e in events] == [
        ("secret.set", {"name": NAME}),
        ("secret.removed", {"name": NAME}),
    ] * 2
    assert not LogEntry.objects.filter(content_type__model="secret").exists()
    assert not auditlog.contains(Secret)


@pytest.mark.parametrize("role", ["Manager", "Staff"])
def test_only_admins_save_keys(client, sign_in, role):
    sign_in(role)
    assert save(client).status_code == 403
    assert not Secret.objects.exists()


def test_rotating_with_two_keys(db, settings):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEYS = [old]
    Secret.objects.create(name=NAME, ciphertext=secrets.encrypt(VALUE))
    saved_at = Secret.objects.get().updated_at

    settings.FIELD_ENCRYPTION_KEYS = [new, old]  # the new key goes first
    assert secrets.get(NAME) == VALUE
    call_command("rotate_secrets")

    settings.FIELD_ENCRYPTION_KEYS = [new]  # the old one can now be dropped
    assert secrets.get(NAME) == VALUE
    assert Secret.objects.get().updated_at == saved_at
    settings.FIELD_ENCRYPTION_KEYS = [old]
    with pytest.raises(InvalidToken):
        secrets.get(NAME)


def test_a_wrong_key_raises_and_changes_nothing(db, settings):
    Secret.objects.create(name=NAME, ciphertext=secrets.encrypt(VALUE))
    before = bytes(Secret.objects.get().ciphertext)
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    with pytest.raises(InvalidToken):
        secrets.get(NAME)
    with pytest.raises(InvalidToken):
        call_command("rotate_secrets")
    assert bytes(Secret.objects.get().ciphertext) == before


def test_a_failing_key_form_reports_no_value(client, sign_in, settings, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise RuntimeError("boom")

    sign_in("Admin")
    monkeypatch.setattr(activity, "log", fail)  # after the key was encrypted, still in the view
    settings.ADMINS = [("Ops", "ops@example.com")]
    client.raise_request_exception = False
    assert save(client).status_code == 500
    [report] = mail.outbox
    assert "value = '********************'" in report.body
    assert VALUE not in report.body
    assert VALUE not in caplog.text
