"""Signing in to Towbook from the portal and importing what it holds. Made-up data only."""

import logging
import sys
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.signals import got_request_exception
from django.db import connection
from django.utils import timezone
from django.views.debug import get_exception_reporter_class
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.consent.models import ConsentEvent, ConsentState, Suppression
from apps.contacts.models import Contact, ContactMethod
from apps.core.models import ActivityEvent, SiteSettings
from apps.imports.models import ImportBatch, TowbookPull
from apps.imports.towbook import client as towbook
from apps.imports.towbook import fake, pull

FORM = "/admin/imports/importbatch/towbook/"
PASSWORD = "only-in-this-test-7Hq&x"


@pytest.fixture(autouse=True)
def no_tries_left_over(db):
    cache.clear()  # the count of tries outlives a test that commits for real


@pytest.fixture
def manager(sign_in):
    return sign_in("Manager")


@pytest.fixture
def stand_in(monkeypatch, settings):
    """A server set to "live", with a fake Towbook of the test's own behind it."""
    settings.PROVIDER_TOWBOOK = "live"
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


def test_the_practice_page_says_so_and_asks_for_no_login(client, manager):
    response = client.get(FORM)
    shown = response.content.decode()
    assert "Practice mode: this server is not connected to Towbook" in shown
    assert "written" in shown
    assert "Try it with made-up calls" in shown
    assert list(response.context["form"].fields) == ["date_from", "date_to", "rentals_only"]
    assert not response.context["form"]["rentals_only"].value()  # everyone, unless ticked
    assert 'type="password"' not in shown


def test_a_practice_read_needs_no_login_and_counts_no_tries(client, manager, run_jobs):
    today = timezone.localdate()
    form = {"date_from": (today - timedelta(days=365)).isoformat(), "date_to": today.isoformat()}
    for _ in range(7):  # more than a person may try on the real Towbook
        assert client.post(FORM, form).status_code == 302
        run_jobs()

    assert ImportBatch.objects.count() == 7
    assert latest().status == "uploaded"
    assert latest().file_name.startswith("PRACTICE ")


def test_a_login_typed_on_a_practice_server_is_not_used(client, manager, monkeypatch):
    sent = []

    def transport(method, url, headers, body):
        sent.append(body or b"")
        return fake.transport(method, url, headers, body)

    monkeypatch.setattr(pull, "transport", lambda: transport)

    sign_in_to_towbook(client)  # as from a page loaded before the server was set back to practice

    assert not any(PASSWORD.encode() in body or b"dispatch-user" in body for body in sent)
    assert PASSWORD not in everything_stored()


def test_the_real_page_asks_for_the_login(client, manager, settings):
    settings.PROVIDER_TOWBOOK = "live"
    response = client.post(FORM, {"date_from": "2026-01-01", "date_to": "2026-02-01"})

    assert set(response.context["form"].errors) == {"username", "password"}
    assert "Sign in and read calls" in response.content.decode()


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
    assert offered["Note"] == "note"
    assert offered["Rental"] == "ignore"
    people = {c.first_name or "(none)": c for c in Contact.objects.all()}
    assert sorted(people) == ["(none)", "Ann", "Bo", "Cy"]
    assert {c.source for c in people.values()} == {"towbook"}
    tags = sorted(tag.name for tag in people["Cy"].tags.all())
    assert tags == ["Towbook problem customer", "Towbook rental"]
    assert ContactMethod.objects.filter(kind="phone").count() == 4
    assert ContactMethod.objects.get(kind="email").value == "bo@example.com"
    assert people["Bo"].notes == "Address: 12 Example Road, Jacksonville, FL 32205"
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


def test_without_the_rentals_tick_every_customer_is_imported_and_tagged(
    client, manager, run_jobs, stand_in
):
    sign_in_to_towbook(client, rentals_only="")
    run_jobs()

    batch = ImportBatch.objects.get()
    shown = client.get(page(batch) + "?step=map")
    assert shown.context["form"]["rule_all"].value() is True
    assert b"Which rows to import?" in shown.content
    assert b"Which rows are rentals?" not in shown.content

    import_it(client, run_jobs, batch)

    assert batch.counts["excluded"] == 0
    tagged = {
        tag: Contact.objects.filter(tags__name=tag).count()
        for tag in ("Towbook rental", "Towbook tow customer", "Towbook motor club",
                    "Towbook cancelled only")
    }  # fmt: skip
    assert tagged == {
        "Towbook rental": 4,
        "Towbook tow customer": 1,
        "Towbook motor club": 1,
        "Towbook cancelled only": 1,
    }
    assert Contact.objects.count() == 7
    # Importing is not consent, whoever they are.
    assert not ConsentEvent.objects.exists()
    assert not ConsentState.objects.exists()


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


def test_an_error_report_holds_no_password(client, manager, monkeypatch, settings):
    settings.PROVIDER_TOWBOOK = "live"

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


# found by review


def map_form(client, batch):
    return client.get(page(batch) + "?step=map").context["form"]


def latest():
    return ImportBatch.objects.order_by("-pk").first()


def kinds_of(contact):
    return sorted(tag.name for tag in contact.tags.all() if tag.name.startswith("Towbook "))


def test_a_contact_keeps_only_the_most_telling_kind(client, manager, run_jobs, stand_in):
    number = "9045550152"
    called_off = fake.call(1, 40, [("Mike Sample", number, "", False)], status=255)
    stand_in.calls = [called_off]
    sign_in_to_towbook(client, rentals_only="")
    run_jobs()
    import_it(client, run_jobs, latest())
    assert kinds_of(Contact.objects.get()) == ["Towbook cancelled only"]

    # Later they rent, and someone else on the same number calls off a job.
    rented = fake.call(2, 2, [("Mike Sample", number, "", False)])
    other = fake.call(3, 1, [("Sara Sample", number, "", False)], status=255)
    stand_in.calls = [rented, called_off, other]
    sign_in_to_towbook(client, rentals_only="")
    run_jobs()
    import_it(client, run_jobs, latest())

    assert latest().counts["update"] == 1
    assert kinds_of(Contact.objects.get()) == ["Towbook rental"]


def test_an_earlier_ignored_tags_column_does_not_lose_the_kinds(
    client, manager, run_jobs, stand_in
):
    sign_in_to_towbook(client)
    run_jobs()
    preview_as(client, run_jobs, latest(), {"rule_all": "on"}, Tags="ignore")  # remembered

    sign_in_to_towbook(client, rentals_only="")
    run_jobs()
    import_it(client, run_jobs, latest())

    assert Contact.objects.filter(tags__name="Towbook motor club").count() == 1


def test_everyone_read_after_rentals_only_adds_the_rest_and_copies_no_one(
    client, manager, run_jobs, stand_in
):
    sign_in_to_towbook(client)
    run_jobs()
    import_it(client, run_jobs, latest())
    assert not Contact.objects.filter(first_name="Tow").exists()

    sign_in_to_towbook(client, rentals_only="")
    run_jobs()
    import_it(client, run_jobs, latest())

    assert latest().counts["new"] == 3  # the tow, motor club and cancelled ones
    assert Contact.objects.count() == 7
    assert Contact.objects.filter(tags__name="Towbook rental").count() == 4


def test_an_uploaded_file_that_says_no_is_not_pre_ticked(client, manager, run_jobs):
    head = "Name,Phone,Rental\n"
    for text in (head + "Ann Sample,904-555-0141,Yes\n", head + "Tow Person,904-555-0151,No\n"):
        upload = SimpleUploadedFile("customers.csv", text.encode(), "text/csv")
        client.post("/admin/imports/importbatch/add/", {"file": upload, "source": "towbook"})
        run_jobs()
        form = map_form(client, latest())
        if "No" not in text:
            import_it(client, run_jobs, latest())

    assert not form["rule_all"].value()


def test_made_up_people_are_marked_as_such(client, manager, run_jobs):
    sign_in_to_towbook(client)
    run_jobs()
    batch = latest()
    assert batch.file_name.startswith("PRACTICE ")
    assert b"these people are made up" in client.get(page(batch)).content
    import_it(client, run_jobs, batch)
    assert Contact.objects.filter(tags__name="Practice data").count() == Contact.objects.count()


def preview_as(client, run_jobs, batch, rule, **columns):
    """Preview with the mapping as offered, but for the headings named, and this rentals rule."""
    form = map_form(client, batch)
    data = {"action": "preview", "headings": form.sheet.signature} | rule
    data |= {
        f"column_{i}": columns.get(name, form[f"column_{i}"].value())
        for i, name in enumerate(form.sheet.names)
    }
    client.post(page(batch), data)
    run_jobs()


def test_made_up_people_are_tagged_even_when_the_tags_column_is_ignored(client, manager, run_jobs):
    sign_in_to_towbook(client)
    run_jobs()
    preview_as(client, run_jobs, latest(), {"rule_all": "on"}, Tags="ignore")
    client.post(page(latest()), {"action": "commit"})
    run_jobs()

    assert Contact.objects.count() == 4
    assert Contact.objects.filter(tags__name="Practice data").count() == 4


def test_going_back_to_the_columns_keeps_what_was_chosen_for_this_import(
    client, manager, run_jobs, stand_in
):
    sign_in_to_towbook(client)
    run_jobs()
    preview_as(client, run_jobs, latest(), {"rule_column": "name", "rule_values": "ann sample"})
    assert latest().counts["excluded"] == 3

    form = map_form(client, latest())

    assert not form["rule_all"].value()
    assert form["rule_column"].value() == "name"
    assert form["rule_values"].value() == ["ann sample"]


def test_made_up_people_are_not_imported_once_test_mode_is_off(client, manager, run_jobs, settings):
    sign_in_to_towbook(client)
    run_jobs()
    batch = latest()
    form = map_form(client, batch)
    data = {"action": "preview", "headings": form.sheet.signature, "rule_all": "on"}
    data |= {f"column_{i}": form[f"column_{i}"].value() for i in range(len(form.sheet.names))}
    client.post(page(batch), data)
    run_jobs()
    settings.FORCE_TEST_MODE = False
    SiteSettings.objects.update(test_mode=False)

    response = client.post(page(batch), {"action": "commit"}, follow=True)
    run_jobs()

    assert "only while the portal is in test mode" in response.content.decode()
    assert not Contact.objects.exists()


def test_the_sign_in_is_erased_even_when_working_the_calls_out_fails(
    client, manager, run_jobs, stand_in, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("made to fail")

    monkeypatch.setattr(pull.customers, "customers", broken)
    sign_in_to_towbook(client)

    run_jobs()

    assert latest().status == "failed"
    assert bytes(TowbookPull.objects.get().session) == b""


def test_a_job_on_the_clock_erases_a_sign_in_whose_read_never_ran(client, manager, stand_in):
    sign_in_to_towbook(client)
    ImportBatch.objects.update(ts=timezone.now() - timedelta(hours=2))
    (periodic,) = [
        periodic
        for periodic in app.periodic_registry.periodic_tasks.values()
        if periodic.task.name == "imports.forget_towbook_sessions"
    ]
    assert periodic.cron == "*/10 * * * *"
    assert periodic.task.lock is None  # never held up by an import

    periodic.task(0)

    assert bytes(TowbookPull.objects.get().session) == b""


def test_a_second_read_waits_for_the_first(client, manager, stand_in):
    sign_in_to_towbook(client)
    asked = len(stand_in.requests)

    response = sign_in_to_towbook(client)

    assert "already under way" in response.content.decode()
    assert len(stand_in.requests) == asked
    assert ImportBatch.objects.count() == 1


def test_a_press_turned_away_for_the_username_uses_up_none_of_the_persons_tries(
    client, sign_in, stand_in
):
    sign_in("Manager")
    for _ in range(5):
        sign_in_to_towbook(client, password="wrong")
    sign_in("Admin")
    for _ in range(5):
        assert "Too many tries" in sign_in_to_towbook(client).content.decode()

    assert sign_in_to_towbook(client, username="another-user").status_code == 302


def test_tries_for_one_towbook_user_are_counted_whoever_makes_them(client, sign_in, stand_in):
    sign_in("Manager")
    for _ in range(5):
        sign_in_to_towbook(client, password="wrong")
    asked = len(stand_in.requests)
    sign_in("Admin")

    response = sign_in_to_towbook(client, username=" Dispatch-User ")

    assert "Too many tries" in response.content.decode()
    assert len(stand_in.requests) == asked
    assert "dispatch-user" not in everything_stored().lower()
