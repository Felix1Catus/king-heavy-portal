"""The driver's return inspection on a phone, under the strict policy. Serials are made up."""

import re

import pytest
from django.core.cache import cache
from django.test import Client
from playwright.sync_api import expect

from apps.catalog.models import Attachment, Equipment
from apps.core import csp
from apps.inspections.models import AttachmentUnit, Inspection, Unit
from tests.conftest import PASSWORD, jpeg

pytestmark = pytest.mark.browser

PHONE = {"width": 360, "height": 740}
NOT_A_PICTURE = {"name": "note.jpg", "mimeType": "image/jpeg", "buffer": b"not a picture"}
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
    front.locator("input[type=file]").set_input_files(NOT_A_PICTURE)
    expect(front.get_by_role("status")).to_contain_text("could not be read")
    fits(page)
    take(page, "front")
    expect(front.locator(".status")).to_be_empty()

    # One bad file among several does not hold back the others.
    damage = slot(page, "damage")
    damage.locator("input[type=file]").set_input_files([NOT_A_PICTURE, picture(), picture()])
    expect(damage.locator("img")).to_have_count(2)
    expect(damage.get_by_role("status")).to_contain_text("note.jpg")


def open_inspection(page, live_server, register, call):
    page.goto(f"{live_server.url}/inspect/new/")
    page.get_by_label("Return call number").fill(call)
    page.get_by_label("Machine (sticker number)").select_option(str(register[0].pk))
    page.get_by_role("button", name="Continue").click()
    expect(page.get_by_role("heading", name="#3 317G")).to_be_visible()
    page.wait_for_load_state("load")
    return Inspection.objects.get()


def complete(page):
    """Every photo and answer a return needs."""
    for key in ALWAYS:
        take(page, key)
    page.get_by_role("group", name="Do the sticker number").get_by_text("Yes, they match").click()
    page.get_by_role("group", name="Fuel gauge now").get_by_text("Full").click()
    page.get_by_label("Hour meter now").fill("12")
    page.get_by_role("group", name="Cleanliness").get_by_text("Clean", exact=True).click()
    page.get_by_role("group", name="Condition").get_by_text("No new damage").click()
    page.get_by_label("Where it was returned").fill("Yard")


def test_a_photo_that_did_not_go_holds_the_submit_back(page, live_server, register, session):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    inspection = open_inspection(page, live_server, register, "558")
    complete(page)

    page.route("**/photos/", lambda route: route.abort())
    damage = slot(page, "damage")
    damage.locator("input[type=file]").set_input_files([picture(), picture()])
    expect(damage.get_by_role("status")).to_contain_text("No signal. 2 photos not sent.")

    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Photos not sent: Damage.")).to_be_visible()
    assert Inspection.objects.get().status == "draft"

    page.unroute("**/photos/")
    damage.get_by_role("button", name="Try again").click()
    expect(damage.locator("img")).to_have_count(2)
    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Inspection hold", exact=True)).to_be_visible()
    assert inspection.photos.filter(slot="damage").count() == 2


def test_picking_again_while_a_photo_is_on_its_way_loses_nothing(
    page, live_server, register, session
):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    inspection = open_inspection(page, live_server, register, "559")
    held = []
    page.route("**/photos/", held.append)
    damage = slot(page, "damage")
    box = damage.locator("input[type=file]")
    box.set_input_files(picture())
    expect(damage.get_by_role("status")).to_contain_text("Sending")
    box.set_input_files(picture())  # the first is still on its way
    expect(damage.get_by_role("status")).to_contain_text("Sending 2 photos")

    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Still sending: Damage.")).to_be_visible()

    held[0].continue_()
    expect(damage.locator("img")).to_have_count(1)
    for _ in range(100):  # the second follows the first
        if len(held) == 2:
            break
        page.wait_for_timeout(100)
    held[1].continue_()
    expect(damage.locator("img")).to_have_count(2)
    expect(damage.locator(".status")).to_be_empty()
    assert inspection.photos.count() == 2


def test_no_signal_and_signed_out_are_said_and_the_page_is_not_left(
    page, live_server, register, session
):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    open_inspection(page, live_server, register, "560")
    complete(page)
    here = page.url

    page.route("**/save/", lambda route: route.abort())
    page.get_by_label("Where it was returned").fill("Back gate")
    expect(page.get_by_text("Not saved. No signal.")).to_be_visible()
    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Not sent: your answers could not be saved.")).to_be_visible()
    assert page.url == here
    assert Inspection.objects.get().status == "draft"

    page.unroute("**/save/")
    page.context.clear_cookies()
    page.get_by_label("Where it was returned").fill("Side gate")
    expect(page.get_by_text("Not saved. You are signed out.")).to_be_visible()
    expect(page.get_by_role("link", name="Sign in again").first).to_be_visible()

    # Signing in again in another tab, which changes the tokens: the same page carries on.
    other = page.context.new_page()
    other.goto(f"{live_server.url}/accounts/login/")
    other.get_by_label("Email").fill("driver@example.com")
    other.get_by_label("Password").fill(PASSWORD)
    other.get_by_role("button", name="Sign In").click()
    expect(other.get_by_role("link", name="New return inspection")).to_be_visible()
    other.close()
    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Inspection hold", exact=True)).to_be_visible()
    assert Inspection.objects.get().location == "Side gate"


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


def test_a_photo_that_was_turned_down_holds_the_submit_once(page, live_server, register, session):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    open_inspection(page, live_server, register, "561")
    complete(page)
    damage = slot(page, "damage")
    damage.locator("input[type=file]").set_input_files(NOT_A_PICTURE)
    expect(damage.locator(".status")).to_contain_text("could not be read")

    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Not accepted: Damage.")).to_be_visible()
    assert Inspection.objects.get().status == "draft"
    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Inspection hold", exact=True)).to_be_visible()


def test_photos_cannot_be_picked_while_the_submit_is_on_its_way(
    page, live_server, register, session
):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    inspection = open_inspection(page, live_server, register, "562")
    complete(page)
    page.wait_for_timeout(1500)  # the last autosave is done
    held = []
    page.route("**/save/", held.append)
    page.get_by_role("button", name="Submit inspection").click()
    damage = slot(page, "damage").locator("input[type=file]")
    expect(damage).to_be_disabled()
    expect(slot(page, "front").get_by_role("button", name="Remove")).to_be_disabled()
    page.get_by_role("button", name="Submit inspection").click()  # a second tap does nothing

    assert len(held) == 1
    held[0].continue_()
    expect(page.get_by_text("Inspection hold", exact=True)).to_be_visible()
    assert inspection.photos.count() == len(ALWAYS)


def test_a_link_asks_before_an_unsent_photo_is_lost(page, live_server, register, session):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    open_inspection(page, live_server, register, "563")
    page.route("**/photos/", lambda route: route.abort())
    damage = slot(page, "damage")
    damage.locator("input[type=file]").set_input_files(picture())
    expect(damage.locator(".status")).to_contain_text("1 photo not sent.")

    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    page.get_by_role("link", name="Change machine or attachments").click()
    expect(page.get_by_role("heading", name="#3 317G")).to_be_visible()
    assert asked == ["Not everything has been sent yet. Leave and lose it?"]

    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("link", name="Change machine or attachments").click()
    expect(page.get_by_role("heading", name="Which machine came back?")).to_be_visible()


def test_one_photo_is_sent_at_a_time(page, live_server, register, session):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    open_inspection(page, live_server, register, "564")
    held = []
    page.route("**/photos/", held.append)
    for key in ("front", "back"):
        slot(page, key).locator("input[type=file]").set_input_files(picture())
    expect(slot(page, "back").locator(".status")).to_contain_text("Sending")
    page.wait_for_timeout(1000)
    assert len(held) == 1  # the second waits, and its two minutes have not started
    held[0].continue_()
    expect(slot(page, "front").locator("img")).to_have_count(1)
    for _ in range(100):
        if len(held) == 2:
            break
        page.wait_for_timeout(100)
    held[1].continue_()
    expect(slot(page, "back").locator("img")).to_have_count(1)


def test_an_answer_the_server_will_not_keep_is_said(page, live_server, register, session):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    open_inspection(page, live_server, register, "565")
    page.get_by_label("Hour meter now").fill("12.55")
    expect(page.locator("#saved")).to_contain_text("Not saved: Hour meter now:")
    page.get_by_label("Hour meter now").fill("12.5")
    expect(page.locator("#saved")).to_have_text("Answers saved.")


def test_back_never_puts_older_answers_over_newer_ones(page, live_server, register, session):
    page.set_viewport_size(PHONE)
    page.context.add_cookies([session])
    inspection = open_inspection(page, live_server, register, "566")
    complete(page)
    page.get_by_role("button", name="Save and finish later").click()
    expect(page.get_by_text("Saved. Finish it when you are ready.")).to_be_visible()

    page.wait_for_load_state("load")
    page.get_by_role("group", name="Condition").get_by_text("Damage or defect").click()
    page.get_by_label("What is damaged, and where").fill("Cracked glass")
    take(page, "damage")
    expect(page.locator("#saved")).to_have_text("Answers saved.")

    page.go_back()  # the page as it was before the damage was seen
    page.wait_for_load_state("load")
    expect(page.get_by_label("Damage or defect")).to_be_checked()
    page.get_by_role("button", name="Submit inspection").click()
    expect(page.get_by_text("Inspection hold", exact=True)).to_be_visible()
    inspection.refresh_from_db()
    assert (inspection.condition, inspection.damage_note) == ("damage", "Cracked glass")
