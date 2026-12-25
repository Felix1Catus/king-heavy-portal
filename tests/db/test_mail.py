"""A8: Django's mail behind the test list, then Postmark. No test reaches Postmark itself: the HTTP
call is replaced, so what is asserted is the request anymail would have made.
"""

import io
import json
import logging
import threading

import pytest
import requests
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMultiAlternatives, mail_admins, send_mail
from django.db import IntegrityError, transaction
from pytest_socket import SocketBlockedError, disable_socket, enable_socket

from apps.contacts.models import Contact, ContactMethod
from apps.core import activity, jobs, secrets, tasks
from apps.core.models import Secret, SiteSettings, TestAddress
from apps.messaging.mail import MailNotSent
from config.settings import base
from tests.conftest import PASSWORD

GUARD = "apps.messaging.mail.GuardedEmailBackend"
TOKEN = "postmark-token-91c4"  # made up
LISTED = "listed@example.com"
UNLISTED = "stranger@example.com"
RESET = "/accounts/password/reset/"


class Postmark:
    """Stands in for api.postmarkapp.com: keeps each request and answers `status`."""

    def __init__(self):
        self.requests = []
        self.status = 200

    def answer(self, method, url, **kwargs):  # replaces a bound method: no session comes
        data = json.loads(kwargs["data"])
        self.requests.append(
            {"url": url, "token": kwargs["headers"].get("X-Postmark-Server-Token"), **data}
        )
        response = requests.Response()
        response.status_code = self.status
        response.url = url
        body = {"ErrorCode": 0, "Message": "OK", "MessageID": "m-1", "To": data["To"]}
        response._content = json.dumps(body).encode()
        return response


@pytest.fixture
def postmark(monkeypatch):
    stub = Postmark()
    monkeypatch.setattr(requests.Session, "request", stub.answer)
    return stub


@pytest.fixture
def guard(settings):
    """The real backend (tests otherwise get Django's memory one), with the live provider."""
    settings.EMAIL_BACKEND = GUARD
    settings.PROVIDER_EMAIL = "live"
    return settings


def save_token():
    Secret.objects.create(name="postmark_server_token", ciphertext=secrets.encrypt(TOKEN))


def on_the_list(address=LISTED):
    TestAddress.objects.create(channel="email", address=address)


def test_mail_setting_is_the_guard():
    assert base.EMAIL_BACKEND == GUARD


@pytest.mark.parametrize("forced", [False, True], ids=["switch", "forced by the server"])
def test_test_mode_drops_reset_mail_to_an_unlisted_address(
    client, make_user, guard, postmark, forced
):
    save_token()
    guard.FORCE_TEST_MODE = forced
    SiteSettings.objects.update_or_create(pk=1, defaults={"test_mode": not forced})
    user = make_user("Staff", UNLISTED)

    assert client.post(RESET, {"email": user.email}).status_code == 302
    assert postmark.requests == []

    on_the_list(UNLISTED)
    assert client.post(RESET, {"email": user.email}).status_code == 302
    [sent] = postmark.requests
    assert sent["url"] == "https://api.postmarkapp.com/email"
    assert (sent["To"], sent["token"]) == (UNLISTED, TOKEN)
    assert "/accounts/password/reset/key/" in sent["TextBody"]


def test_only_listed_recipients_are_kept(db, guard, postmark):
    save_token()
    on_the_list()
    message = EmailMultiAlternatives(
        "s",
        "b",
        to=[f"Them <{LISTED.upper()}>", UNLISTED, f'"{LISTED}" <{UNLISTED}>'],
        cc=[f"{UNLISTED}, {LISTED}"],
        bcc=[UNLISTED],
        headers={"Cc": UNLISTED},
    )
    message.esp_extra = {"To": UNLISTED, "Bcc": UNLISTED}
    assert message.send() == 1
    [sent] = postmark.requests
    assert (sent["To"], sent["Cc"]) == (LISTED, LISTED)
    assert UNLISTED not in json.dumps(sent)


def test_with_test_mode_off_anyone_gets_it_from_the_address_in_settings(db, guard, postmark):
    save_token()
    SiteSettings.objects.update_or_create(
        pk=1, defaults={"test_mode": False, "email_from_alerts": "alerts@example.com"}
    )
    assert send_mail("s", "b", None, [UNLISTED]) == 1
    send_mail("s", "b", "someone@example.com", [UNLISTED])  # a sender that was chosen stays
    assert [(sent["To"], sent["From"]) for sent in postmark.requests] == [
        (UNLISTED, "alerts@example.com"),
        (UNLISTED, "someone@example.com"),
    ]


def test_the_fake_provider_never_opens_a_socket(db, guard, caplog):
    save_token()
    SiteSettings.objects.update_or_create(pk=1, defaults={"test_mode": False})
    caplog.set_level(logging.INFO)
    disable_socket()  # every Python socket, this machine included; psycopg's are not Python's
    try:
        guard.PROVIDER_EMAIL = "fake"
        assert send_mail("s", "b", None, [UNLISTED]) == 0
        # The same message with the live provider does try, so the block above proves something.
        guard.PROVIDER_EMAIL = "live"
        with pytest.raises(SocketBlockedError):
            send_mail("s", "b", None, [UNLISTED])
    finally:
        enable_socket()
    assert "the email provider is fake" in caplog.text
    assert UNLISTED not in caplog.text


def test_live_without_a_saved_token_sends_nothing(db, guard, postmark, caplog):
    on_the_list()
    with pytest.raises(MailNotSent, match="no Postmark server token"):
        send_mail("s", "b", None, [LISTED])
    assert send_mail("s", "b", None, [LISTED], fail_silently=True) == 0
    assert postmark.requests == []
    assert "mail not sent: MailNotSent" in caplog.text


def test_a_refusal_names_no_address_and_no_key(db, guard, postmark):
    save_token()
    on_the_list()
    postmark.status = 500
    with pytest.raises(MailNotSent) as caught:
        send_mail("s", "b", None, [LISTED])
    assert str(caught.value) == "Postmark did not take it (HTTP 500)"
    assert caught.value.__suppress_context__  # anymail's text, with the message in it, is dropped


def test_a_forced_500_on_a_key_form_mails_no_posted_value(
    client, sign_in, guard, postmark, monkeypatch
):
    def fail(*args, **kwargs):
        raise RuntimeError("boom")

    save_token()
    on_the_list()
    guard.ADMINS = [("", LISTED)]
    sign_in("Admin")
    monkeypatch.setattr(activity, "log", fail)  # after the key was encrypted, still in the view
    client.raise_request_exception = False
    value = "test-token-4f9a2c71d0b8"
    response = client.post("/admin/core/secret/add/", {"name": "twilio_auth_token", "value": value})
    assert response.status_code == 500

    [report] = postmark.requests
    assert report["To"] == LISTED
    assert "value = '********************'" in report["TextBody"]
    everything = json.dumps({key: value for key, value in report.items() if key != "token"})
    for hidden in (value, TOKEN, PASSWORD, client.cookies["sessionid"].value):
        assert hidden not in everything


def test_a_failed_job_mails_the_admins(run_jobs, guard, postmark, monkeypatch):
    """The worker logs it from its event loop, where the test list cannot be read directly."""

    def fail(name):
        raise RuntimeError("boom")

    save_token()
    on_the_list()
    guard.ADMINS = [("", LISTED)]
    monkeypatch.setattr(tasks, "_beat", fail)
    jobs.defer(tasks.heartbeat_rt, timestamp=0)
    run_jobs()
    for thread in threading.enumerate():
        if thread.name == "error-mail":
            thread.join(timeout=10)
    [report] = postmark.requests
    assert report["To"] == LISTED
    assert "core.heartbeat_rt" in report["Subject"]
    assert "RuntimeError\nboom" in report["TextBody"]


@pytest.mark.parametrize("path", ["/healthz", "/healthz/backup"])
def test_a_health_check_that_says_fail_mails_nobody(db, client, guard, postmark, path):
    """Uptime checks ask every few minutes and raise the alarm themselves (platform.md 9)."""
    save_token()
    on_the_list()
    guard.ADMINS = [("", LISTED)]
    assert client.get(path).status_code == 503  # no heartbeat; BACKUP_CHECK is off
    assert postmark.requests == []


def test_an_unknown_address_gets_no_mail(client, db):
    assert client.post(RESET, {"email": UNLISTED}).status_code == 302
    assert mail.outbox == []


def test_error_mail_that_cannot_be_sent_does_not_break_the_caller(db, guard, postmark):
    guard.ADMINS = [("", LISTED)]
    on_the_list()  # no token saved
    mail_admins("s", "b", fail_silently=True)
    logging.getLogger("apps").error("something failed")  # does not raise
    assert postmark.requests == []


@pytest.fixture
def console():
    """What the console handler writes, as gcplogs would get it."""
    handler, log = logging.getHandlerByName("console"), io.StringIO()
    previous = handler.setStream(log)
    yield log
    handler.setStream(previous)


def test_what_postgresql_quotes_from_a_row_is_neither_logged_nor_mailed(db, settings, console):
    """ "DETAIL:  Key (kind, value)=(phone, +1...) already exists." is how a number got out."""
    settings.ADMINS = [("", LISTED)]
    number = {"kind": "phone", "value": "+19045550142"}
    ContactMethod.objects.create(contact=Contact.objects.create(), **number)
    try:
        with transaction.atomic():
            ContactMethod.objects.create(contact=Contact.objects.create(), **number)
    except IntegrityError:
        logging.getLogger("apps").exception("could not save")
    [report] = mail.outbox
    for text in (console.getvalue(), report.body):
        assert "contactmethod_unique" in text  # what went wrong is still said
        assert "9045550142" not in text


def fail(*args, **kwargs):
    raise RuntimeError("boom")


def test_a_forced_500_on_a_search_mails_nothing_that_was_searched_for(
    client, sign_in, settings, monkeypatch, console
):
    sign_in("Admin")
    settings.ADMINS = [("", LISTED)]
    monkeypatch.setattr("apps.contacts.admin.search", fail)
    client.raise_request_exception = False
    contacts = "/admin/contacts/contact/"
    asked = f"{contacts}?q=ann.private%40example.com"
    response = client.get(
        contacts,
        {"q": "ann.private@example.com"},
        HTTP_REFERER=f"https://testserver{asked}",
        RAW_URI=asked,  # as gunicorn sets it
    )
    assert response.status_code == 500
    [report] = mail.outbox
    assert f"Request URL: http://testserver{contacts}" in report.body
    assert "q = '********************'" in report.body
    for text in (report.subject, report.body, console.getvalue()):
        assert "ann.private" not in text


def test_a_forced_500_on_an_upload_mails_no_file_name(client, sign_in, settings, monkeypatch):
    sign_in("Admin")
    settings.ADMINS = [("", LISTED)]
    monkeypatch.setattr(activity, "log", fail)
    client.raise_request_exception = False
    file = SimpleUploadedFile("Ann Private calls.csv", b"Name,Phone\n")
    data = {"file": file, "source": "towbook"}
    assert client.post("/admin/imports/importbatch/add/", data).status_code == 500
    [report] = mail.outbox
    assert "Ann Private" not in report.body
