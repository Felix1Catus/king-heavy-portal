"""D3 to D6 in a real browser: write a campaign, check it, and press the buttons."""

import os

import pytest
from playwright.sync_api import expect

from apps.consent.models import ConsentState, ConsentText
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core.models import SiteSettings
from apps.leads.models import Lead
from apps.messaging.models import Campaign
from apps.messaging.providers import fake

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("width", [1280, 390])
def test_write_check_and_book_a_campaign(owner_page, page, errors, width, tmp_path):
    open_page, clean = owner_page
    site = SiteSettings.load()
    site.test_mode, site.marketing_sms_enabled = False, True
    site.twilio_service_marketing = "MG-test"
    site.save()
    for number, name in (("+19045550101", "Ann"), ("+19045550102", "")):
        contact = Contact.objects.create(first_name=name)
        add_method(contact, "phone", number)
        ConsentState.objects.create(
            channel="sms", address=number, purpose="marketing", status="confirmed"
        )
    page.set_viewport_size({"width": width, "height": 900})
    shots = os.environ.get("SHOTS", str(tmp_path))

    open_page("messaging/campaign/add/")
    page.fill("#id_name", "Spring offer")
    page.select_option("#id_channel", "sms")
    page.fill("#id_body", "King Heavy: hi {first_name|there}, 10% off this week.")
    page.check("#id_everyone")
    page.screenshot(path=f"{shots}/write-{width}.png", full_page=True)
    page.locator("button[name=_save]").click()

    page.wait_for_url("**/review/")
    page.screenshot(path=f"{shots}/review-{width}.png", full_page=True)
    assert page.get_by_text("hi Ann").is_visible()
    page.locator("input[type=datetime-local]").fill("2099-01-05T10:00")
    page.locator("form:has(input[value=schedule]) input[name=approved]").check()
    page.get_by_role("button", name="Schedule").click()
    page.wait_for_load_state()
    page.screenshot(path=f"{shots}/booked-{width}.png", full_page=True)
    assert Campaign.objects.get().status == "scheduled"
    clean()
    assert errors == []


@pytest.mark.parametrize(
    ("button", "result"),
    [
        ("Mark as dealt with", "done"),
        ("It is not a no", "kept"),
        ("Stop messaging them", "opted_out"),
        ("Make a lead", "done"),
    ],
)
def test_the_buttons_on_a_reply_work(owner_page, page, errors, button, result):
    open_page, clean = owner_page
    said = fake.reply("+19045550101", "do not text my work number")
    open_page(f"messaging/inboundmessage/{said.pk}/change/")
    with page.expect_response(lambda r: r.request.method == "POST") as posted:
        page.get_by_role("button", name=button).click()
    assert posted.value.status == 302
    page.wait_for_load_state()
    said.refresh_from_db()
    assert said.review_result == result
    assert Lead.objects.count() == (button == "Make a lead")
    clean()
    assert errors == []


def test_wording_is_published_from_its_own_page(owner_page, page, errors):
    open_page, clean = owner_page
    wording = ConsentText.objects.create(key="sms_marketing", body="Words.")
    open_page(f"consent/consenttext/{wording.pk}/change/")
    page.fill("#id_body", "Other words.")
    page.get_by_role("button", name="Publish this wording").click()
    expect(page.get_by_text("Press Save first")).to_be_visible()
    page.get_by_role("button", name="Publish this wording").click()
    expect(page.get_by_text("Published Offers").first).to_be_visible()
    wording.refresh_from_db()
    assert (wording.body, bool(wording.published_at)) == ("Words.", True)
    clean()
    assert errors == []
