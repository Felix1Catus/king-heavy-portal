"""Signing in to Towbook from the portal and importing what it holds. Made-up data only."""

import logging
import sys
from datetime import timedelta

import pytest
from django.core.signals import got_request_exception
from django.db import connection
from django.utils import timezone
from django.views.debug import get_exception_reporter_class
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.consent.models import ConsentEvent, ConsentState, Suppression
from apps.contacts.models import Contact, ContactMethod
from apps.core.models import ActivityEvent
from apps.imports.models import ImportBatch, TowbookPull
from apps.imports.towbook import client as towbook
from apps.imports.towbook import fake, pull

FORM = "/admin/imports/importbatch/towbook/"
PASSWORD = "only-in-this-test-7Hq&x"


@pytest.fixture
def manager(sign_in):
    return sign_in("Manager")


@pytest.fixture
def stand_in(monkeypatch):
    """A fake Towbook of the test's own, to look at and to change."""
    server = fake.FakeTowbook()
    monkeypatch.setattr(pull, "transport", lambda: server)
    return server


def sign_in_to_towbook(client, *, password=PASSWORD, **change):
    today = timezone.localdate()
    form = {
        "username": "dispatch-user",
        "password": password,
        "date_from": (today - timedelta(days=365)).isoformat(),
        "date_to": today.isoformat(),
        "rentals_only": "on",
    }
    return client.post(FORM, form | change)


def page(batch):
    return f"/admin/imports/importbatch/{batch.pk}/change/"


def everything_stored():
    """Every row of every table, as text."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        tables = [name for (name,) in cursor.fetchall()]
        rows = []
        for table in tables:
            cursor.execute(f'SELECT row_to_json(t)::text FROM "{table}" t')  # noqa: S608
            rows += [row for (row,) in cursor.fetchall()]
    return "\n".join(rows)


def import_it(client, run_jobs, batch):
    """The mapping screen as it is offered, every row a rental, then Import."""
    form = client.get(page(batch) + "?step=map").context["form"]
    offered = {name: form[f"column_{i}"].value() for i, name in enumerate(form.sheet.names)}
    data = {"action": "preview", "headings": form.sheet.signature, "rule_all": "on"}
    data |= {f"column_{i}": offered[name] for i, name in enumerate(form.sheet.names)}
    client.post(page(batch), data)
    run_jobs()
    batch.refresh_from_db()
    assert batch.status == "ready", batch.error
    client.post(page(batch), {"action": "commit"})
    run_jobs()
    batch.refresh_from_db()
    assert batch.status == "done", batch.error
    return offered


def test_the_page_says_it_is_practice_and_that_permission_is_needed(client, manager):
    shown = client.get(FORM).content.decode()
    assert "Practice mode" in shown
    assert "written" in shown


def test_the_live_page_does_not_call_itself_practice(client, manager, settings):
    settings.PROVIDER_TOWBOOK = "live"
    assert "Practice mode" not in client.get(FORM).content.decode()
    assert pull.transport() is towbook.https_transport


def test_the_upload_page_leads_there(client, manager):
    assert FORM.encode() in client.get("/admin/imports/importbatch/add/").content


def test_sign_in_read_preview_and_import(client, manager, run_jobs, stand_in, caplog):
    caplog.set_level(logging.DEBUG)

    response = sign_in_to_towbook(client)

    batch = ImportBatch.objects.get()
    assert response.status_code == 302
    assert response["Location"] == page(batch)
    assert batch.source == "towbook"
    assert b"Reading your calls from Towbook" in client.get(page(batch)).content
    # Until the job has run, the session is kept, and only encrypted.
    kept = bytes(TowbookPull.objects.get().session)
    assert kept
    assert b"fake_session" not in kept

    run_jobs()
    batch.refresh_from_db()

    read = TowbookPull.objects.get()
    assert bytes(read.session) == b""
    assert read.summary["read"] == 9
    assert read.summary["motor_club"] == 1
    assert read.summary["cancelled"] == 1
    assert read.summary["not_rental"] == 1
    assert read.summary["customers"] == 4
    assert read.summary["with_email"] == 1
    assert batch.file.name.endswith(".csv")
    assert b"Read 9 calls from Towbook: 4 customers" in client.get(page(batch)).content

    shown = client.get(page(batch) + "?step=map").context["form"]
    assert shown["rule_all"].value() is True  # answered already, at sign-in

    offered = import_it(client, run_jobs, batch)

    assert offered["Name"] == "full_name"
    assert offered["Phone"] == "phone"
    assert offered["Email"] == "email"
    assert offered["Tags"] == "tag"
    assert offered["Rental"] == "ignore"
    people = {c.first_name or "(none)": c for c in Contact.objects.all()}
    assert sorted(people) == ["(none)", "Ann", "Bo", "Cy"]
    assert {c.source for c in people.values()} == {"towbook"}
    assert [tag.name for tag in people["Cy"].tags.all()] == ["Towbook problem customer"]
    assert ContactMethod.objects.filter(kind="phone").count() == 4
    assert ContactMethod.objects.get(kind="email").value == "bo@example.com"
    # Importing is not consent.
    assert not ConsentEvent.objects.exists()
    assert not ConsentState.objects.exists()

    # The password went to Towbook and nowhere else.
    stored = everything_stored()
    assert PASSWORD not in stored
    assert PASSWORD.encode().hex() not in stored
    assert "dispatch-user" not in stored
    assert PASSWORD not in caplog.text
    assert "fake_session" not in caplog.text
    assert PASSWORD.encode() not in batch.read_file()
    # And Towbook was asked for nothing but the sign-in and lists of calls.
    assert set(stand_in.requests) == {
        ("GET", towbook.LOGIN_PATH),
        ("POST", towbook.LOGIN_PATH),
        ("GET", towbook.SEARCH_PATH),
    }
    assert [method for method, _ in stand_in.requests].count("POST") == 1


def test_reading_again_makes_no_copies_and_keeps_opt_outs(client, manager, run_jobs, stand_in):
    Suppression.objects.create(channel="sms", address="+19045550141")
    for _ in range(2):
        sign_in_to_towbook(client)
        run_jobs()
        batch = ImportBatch.objects.order_by("-pk").first()
        import_it(client, run_jobs, batch)

    assert batch.counts["new"] == 0
    assert batch.counts["flags"]["opted_out"] == 1
    assert Contact.objects.count() == 4
    assert Suppression.objects.active().filter(address="+19045550141").exists()


def test_without_the_rentals_tick_the_person_says_which_rows_are_rentals(
    client, manager, run_jobs, stand_in
):
    sign_in_to_towbook(client, rentals_only="")
    run_jobs()

    batch = ImportBatch.objects.get()
    form = client.get(page(batch) + "?step=map").context["form"]
    assert not form["rule_all"].value()
    assert TowbookPull.objects.get().summary["customers"] == 5  # the tow customer too


def test_a_wrong_password_starts_nothing(client, manager, stand_in):
    response = sign_in_to_towbook(client, password="wrong")

    assert response.status_code == 200
    assert "did not accept that username and password" in response.content.decode()
    assert b'value="wrong"' not in response.content  # the box comes back empty
    assert not ImportBatch.objects.exists()
    assert ActivityEvent.objects.filter(verb="import.towbook_refused").count() == 1


def test_tries_are_limited_so_that_towbook_does_not_lock_the_account(client, manager, stand_in):
    for _ in range(5):
        sign_in_to_towbook(client, password="wrong")
    asked = len(stand_in.requests)

    response = sign_in_to_towbook(client)

    assert "Too many tries" in response.content.decode()
    assert len(stand_in.requests) == asked  # Towbook was not asked again
    assert not ImportBatch.objects.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"username": ""},
        {"password": ""},
        {"date_from": "2026-02-01", "date_to": "2026-01-01"},
        {"date_from": "2020-01-01", "date_to": "2026-01-01"},
    ],
)
def test_a_form_that_does_not_add_up_asks_towbook_nothing(client, manager, stand_in, change):
    assert sign_in_to_towbook(client, **change).status_code == 200
    assert stand_in.requests == []


def test_staff_cannot_sign_in_to_towbook(client, sign_in, stand_in):
    sign_in("Staff")
    assert client.get(FORM).status_code == 403
    assert sign_in_to_towbook(client).status_code == 403
    assert stand_in.requests == []


def test_an_error_report_holds_no_password(client, manager, monkeypatch):
    def broken(method, url, headers, body):
        if method == "POST":
            raise RuntimeError("made to fail")
        return fake.transport(method, url, headers, body)

    monkeypatch.setattr(pull, "transport", lambda: broken)
    reports = []

    def report(sender, request, **kwargs):
        reporter = get_exception_reporter_class(request)(request, *sys.exc_info())
        reports.append(reporter.get_traceback_html() + reporter.get_traceback_text())

    got_request_exception.connect(report)
    client.raise_request_exception = False
    try:
        assert sign_in_to_towbook(client).status_code == 500
    finally:
        got_request_exception.disconnect(report)

    (text,) = reports
    assert "made to fail" in text
    assert "only-in-this-test" not in text
    assert "dispatch-user" not in text


def test_a_sign_in_that_ends_before_the_job_says_so(client, manager, run_jobs, stand_in):
    sign_in_to_towbook(client)
    stand_in.calls = []
    stand_in.__class__ = type("Ended", (fake.FakeTowbook,), {"__call__": _signed_out})

    run_jobs()

    batch = ImportBatch.objects.get()
    assert batch.status == "failed"
    assert "Sign in again" in batch.error
    assert bytes(TowbookPull.objects.get().session) == b""
    assert not batch.file
    assert "Sign in again" in client.get(page(batch)).content.decode()


def _signed_out(self, method, url, headers, body):
    return towbook.Reply(302, location=towbook.LOGIN_PATH)


def test_a_read_with_no_one_to_import_says_why(client, manager, run_jobs, stand_in):
    stand_in.calls = [fake.call(1, 1, [("Club Person", "9045550152", "", False)], account="Agero")]

    sign_in_to_towbook(client)
    run_jobs()

    batch = ImportBatch.objects.get()
    assert batch.status == "failed"
    assert batch.error == "No customers to import. Of 1 calls: 1 motor club."
    assert bytes(TowbookPull.objects.get().session) == b""


def test_calls_without_contact_lists_are_called_out(client, manager, run_jobs, stand_in):
    one = fake.call(1, 1, [])
    del one["contacts"]
    stand_in.calls = [one]

    sign_in_to_towbook(client)
    run_jobs()

    assert "Towbook's data may have changed" in ImportBatch.objects.get().error


def test_a_read_that_keeps_stopping_the_worker_is_given_up(client, manager, run_jobs, stand_in):
    sign_in_to_towbook(client)
    ProcrastinateJob.objects.filter(task_name="imports.pull_towbook").update(attempts=3)

    run_jobs()

    batch = ImportBatch.objects.get()
    assert batch.status == "failed"
    assert bytes(TowbookPull.objects.get().session) == b""


def test_a_sign_in_whose_job_never_ran_is_erased(client, manager, stand_in):
    sign_in_to_towbook(client)

    assert pull.forget_old() == 0
    assert pull.forget_old(timezone.now() + timedelta(hours=2)) == 1
    assert bytes(TowbookPull.objects.get().session) == b""
