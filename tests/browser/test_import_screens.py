"""A18 to A21: the import in a real browser, under the admin CSP policy."""

import threading
from pathlib import Path

import pytest
from django.db import connections
from playwright.sync_api import expect

from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.imports import read
from apps.imports.models import ImportBatch
from tests.conftest import empty_queue, run_due_jobs

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).parents[1] / "db" / "fixtures" / "imports"


@pytest.fixture
def work(transactional_db):
    """Run the queued jobs as a worker would: in a thread, as Playwright holds this one's loop."""
    empty_queue()

    def run():
        errors = []

        def target():
            try:
                run_due_jobs()
            except BaseException as error:  # pragma: no cover - reported below
                errors.append(error)
            finally:
                connections.close_all()

        thread = threading.Thread(target=target)
        thread.start()
        thread.join(timeout=60)
        assert not thread.is_alive()
        assert errors == []

    return run


def upload(page, open_page, work, name):
    open_page("imports/importbatch/add/")
    page.set_input_files("input[type=file]", FIXTURES / name)
    page.get_by_role("button", name="Upload", exact=True).click()
    expect(page.get_by_text("A background job is working on the file")).to_be_visible()
    work()  # the page refreshes itself and finds it done
    expect(page.get_by_text("Which rows are rentals?")).to_be_visible(timeout=10_000)
    return ImportBatch.objects.order_by("-pk").first()


def test_the_import_screens_work(work, page, owner_page, errors, monkeypatch):
    open_page, clean = owner_page
    bob = Contact.objects.create(first_name="Bob", last_name="Lee")  # the file says Robert
    add_method(bob, "phone", "9045550117")
    batch = upload(page, open_page, work, "calls.xlsx")
    clean()
    expect(page.get_by_text("Never read").first).to_be_visible()
    expect(page.locator("select[name=column_11]")).to_be_disabled()  # VIN

    page.locator("select[name=rule_column]").select_option("reason")
    page.get_by_role("button", name="Show its values").click()
    page.get_by_label("Equipment Rental (10 rows)").check()
    clean()
    monkeypatch.setattr(read, "WEB_WAIT", 0.2)
    with read.turn():  # another file is being read
        page.get_by_role("button", name="Preview").click()
        expect(page.get_by_text("reading another file")).to_be_visible()
    clean()
    page.get_by_role("button", name="Try again").click()  # sends what was chosen
    expect(page.get_by_text("A background job is working on the file")).to_be_visible()
    clean()
    work()
    expect(page.get_by_text("3 left out as not rentals")).to_be_visible(timeout=10_000)
    batch.refresh_from_db()
    assert batch.status == "ready"
    clean()
    page.get_by_role("link", name="Bad phone: 1").click()
    expect(page.get_by_text("Nobody Reachable", exact=True)).to_be_visible()
    expect(page.get_by_text("Page 1 of 1")).to_be_visible()
    clean()

    page.get_by_role("button", name="Import:").click()
    expect(page.get_by_text("A background job is working on the file")).to_be_visible()
    clean()
    work()
    expect(page.get_by_text("No consent was recorded")).to_be_visible(timeout=10_000)
    clean()

    page.get_by_role("link", name="Conflicts to settle").click()
    expect(page.get_by_text("the portal has “Bob”, the file “Robert”")).to_be_visible()
    clean()
    page.get_by_role("button", name="Use “Robert”").click()
    expect(page.get_by_text("Nothing to settle.")).to_be_visible()
    clean()
    bob.refresh_from_db()
    assert bob.first_name == "Robert"
    assert errors == []


def test_signing_in_to_towbook_and_importing(work, page, owner_page, errors):
    """The practice Towbook: PROVIDER_TOWBOOK is fake in tests."""
    open_page, clean = owner_page
    open_page("imports/importbatch/add/")
    page.get_by_role("link", name="Or sign in to Towbook").click()
    expect(page.get_by_text("Practice mode")).to_be_visible()
    expect(page.locator("input[type=password]")).to_have_count(0)
    expect(page.get_by_label("Only heavy-equipment rentals")).not_to_be_checked()
    clean()
    page.get_by_role("button", name="Try it with made-up calls").click()
    expect(page.get_by_text("Reading your calls from Towbook")).to_be_visible()
    clean()
    work()  # reads the calls, then the file they became
    expect(page.get_by_text("Which rows to import?")).to_be_visible(timeout=10_000)
    expect(page.get_by_text("Read 9 calls from Towbook: 7 customers")).to_be_visible()
    clean()
    expect(page.get_by_label("Every row", exact=True)).to_be_checked()
    page.get_by_role("button", name="Preview").click()
    expect(page.get_by_text("A background job is working on the file")).to_be_visible()
    work()
    page.get_by_role("button", name="Import: 7 new, 0 to update").click(timeout=10_000)
    expect(page.get_by_text("A background job is working on the file")).to_be_visible()
    work()
    expect(page.get_by_text("7 new contacts")).to_be_visible(timeout=10_000)
    clean()
    assert Contact.objects.filter(source="towbook").count() == 7
    assert errors == []
