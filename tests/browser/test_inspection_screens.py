"""The driver's return inspection on a phone, under the strict policy. Serials are made up."""

import re

import pytest
from django.core.cache import cache
from django.test import Client
from playwright.sync_api import expect

from apps.catalog.models import Attachment, Equipment
from apps.core import csp
from apps.inspections.models import AttachmentUnit, Inspection, Unit
from tests.conftest import jpeg

pytestmark = pytest.mark.browser

PHONE = {"width": 360, "height": 740}
ALWAYS = ("sticker", "plate", "front", "back", "left", "right", "fuel", "meter")


@pytest.fixture
def register(transactional_db):
    # Another browser test may have emptied the database, catalog seeds included.
    model, _ = Equipment.objects.get_or_create(code="317g", defaults={"name": "317G"})
    kind, _ = Attachment.objects.get_or_create(code="hammer", defaults={"name": "Hydraulic hammer"})
    machine = Unit.objects.create(number=3, serial="FAKE317G003", equipment=model)
    hammer = AttachmentUnit.objects.create(number=4, serial="FAKEATT004", attachment=kind)
    return machine, hammer


@pytest.fixture
def session(live_server, make_user):
    """A driver's session cookie."""
    cache.clear()
    client = Client()
    client.force_login(make_user("Driver"))
    value = client.cookies["sessionid"].value
    return {"name": "sessionid", "value": value, "url": live_server.url}


def picture(width=3000, height=2000, name="photo.jpg"):
    return {"name": name, "mimeType": "image/jpeg", "buffer": jpeg(width, height).read()}


def fits(page):
    page.wait_for_load_state("load")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.evaluate("window.violations") == []


def slot(page, key):
    return page.locator(f'.slot[data-key="{key}"]')


def take(page, key, file=None):
    """Pick a photo, as from the camera, and wait until it is there."""
    before = slot(page, key).locator("img").count()
    slot(page, key).locator("input[type=file]").set_input_files(file or picture())
    single = key not in ("dirt", "damage")
    expect(slot(page, key).locator("img")).to_have_count(1 if single else before + 1)


def test_a_driver_inspects_a_return_on_a_phone(page, live_server, register, session, errors):
    machine, hammer = register
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])

    response = page.goto(f"{live_server.url}/inspect/")
    assert response.headers["content-security-policy"] == csp.STRICT
    fits(page)
    page.get_by_role("link", name="New return inspection").click()

    page.get_by_label("Return call number").fill("555")
    page.get_by_label("Machine (sticker number)").select_option(str(machine.pk))
    page.get_by_text("#4 · Hydraulic hammer · FAKEATT004").click()
    fits(page)
    page.get_by_role("button", name="Continue").click()
    expect(page.get_by_role("heading", name="#3 317G")).to_be_visible()
    inspection = Inspection.objects.get()
    fits(page)

    # Submitting too early says what is missing and loses nothing.
    page.get_by_label("Where it was returned").fill("Yard")
    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_role("alert")).to_contain_text("Photos still to take")
    expect(page.get_by_label("Where it was returned")).to_have_value("Yard")
    fits(page)

    # An error goes once its question is answered.
    missing = page.locator(".field .error").get_by_text("Say whether it is clean.")
    expect(missing).to_be_visible()
    page.get_by_role("group", name="Cleanliness").get_by_text("Clean", exact=True).click()
    expect(missing).to_have_count(0)

    for key in (*ALWAYS, f"attachment-{hammer.pk}", "damage", "damage"):
        take(page, key)
    stored = inspection.photos.get(slot="front").image
    with stored.open("rb"):
        assert stored.size < 100_000  # made smaller on the phone before it was sent

    slot(page, "damage").get_by_role("button", name="Remove").first.click()
    expect(slot(page, "damage").locator("img")).to_have_count(1)

    matches = page.get_by_role("group", name="Do the sticker number and the serial plate match?")
    matches.get_by_text("No, they do not match").click()
    expect(page.get_by_text("They do not match: stop and call dispatch.").first).to_be_visible()
    matches.get_by_text("Yes, they match").click()
    expect(page.get_by_text("They do not match: stop and call dispatch.").first).to_be_hidden()
    page.get_by_role("group", name="Do the attachments match the list?").get_by_text(
        "Yes, they match"
    ).click()
    page.get_by_role("group", name="Fuel gauge now").get_by_text("3/4").click()
    page.get_by_label("Hour meter now").fill("120.5")
    page.get_by_role("group", name="Cleanliness").get_by_text("Clean", exact=True).click()
    page.get_by_role("group", name="Condition").get_by_text("Damage or defect").click()
    page.get_by_label("What is damaged, and where").fill("Scratch on the left door")

    # What was typed is saved: closing the page loses nothing.
    with page.expect_response(lambda r: r.url.endswith("/save/") and r.status == 204):
        page.get_by_label("Where it was returned").fill("Back gate")
    page.reload()
    expect(page.get_by_label("Where it was returned")).to_have_value("Back gate")
    expect(page.get_by_label("Hour meter now")).to_have_value("120.5")
    expect(page.get_by_label("Damage or defect")).to_be_checked()
    fits(page)

    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Inspection hold", exact=True)).to_be_visible()
    assert "RETURNED / INSPECTION HOLD" in page.get_by_label("Discord update").input_value()
    page.get_by_role("button", name="Copy the update").click()
    expect(page.locator("[data-copy]")).to_have_text(
        re.compile("Copied|Press and hold the text to copy it")
    )
    fits(page)
    assert errors == []


def test_a_file_that_is_not_a_photo_is_said_and_can_be_retried(
    page, live_server, register, session, errors
):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    page.goto(f"{live_server.url}/inspect/new/")
    page.get_by_label("Return call number").fill("556")
    page.get_by_label("Machine (sticker number)").select_option(str(register[0].pk))
    page.get_by_role("button", name="Continue").click()
    expect(page.get_by_role("heading", name="#3 317G")).to_be_visible()
    fits(page)

    front = slot(page, "front")
    front.locator("input[type=file]").set_input_files(
        {"name": "note.jpg", "mimeType": "image/jpeg", "buffer": b"not a picture"}
    )
    expect(front.get_by_role("status")).to_contain_text("could not be read")
    expect(front.get_by_role("button", name="Try again")).to_be_visible()
    expect(page.get_by_role("button", name="Submit inspection")).to_be_enabled()
    fits(page)
    take(page, "front")


def test_without_script_the_photos_go_with_the_form(browser, live_server, register, session):
    context = browser.new_context(java_script_enabled=False, viewport=PHONE)
    context.add_cookies([session])
    page = context.new_page()
    page.goto(f"{live_server.url}/inspect/new/")
    page.get_by_label("Return call number").fill("557")
    page.get_by_label("Machine (sticker number)").select_option(str(register[0].pk))
    page.get_by_role("button", name="Continue").click()

    slot(page, "front").locator("input[type=file]").set_input_files(picture(800, 600))
    page.get_by_label("Where it was returned").fill("Yard")
    page.get_by_role("button", name="Save and finish later").click()
    expect(page.get_by_text("Saved. Finish it when you are ready.")).to_be_visible()
    expect(slot(page, "front").locator("img")).to_have_count(1)
    expect(page.get_by_label("Where it was returned")).to_have_value("Yard")
    slot(page, "front").get_by_role("button", name="Remove").click()
    expect(slot(page, "front").locator("img")).to_have_count(0)
    context.close()
