"""Stage d end to end on the fake providers: a customer opts in, the owner writes an offer, checks
it and sends it, replies and a STOP come back, and the report shows what followed.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
import time_machine
from django.db import connections

from apps.accounts.models import User
from apps.consent import services as consent
from apps.consent.models import ConsentState, ConsentText
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core.models import SiteSettings
from apps.leads.models import Lead
from apps.messaging import campaigns
from apps.messaging.models import Campaign, FakeCall
from apps.messaging.providers import fake
from tests.conftest import run_due_jobs

pytestmark = pytest.mark.browser

TEN_AM = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)
ANN, ANN_EMAIL, BOB, CARA = "+19045550101", "ann@example.com", "+19045550111", "+19045550112"


def work():
    """The background worker's turn, on a thread of its own beside the browser."""

    def run():
        try:
            for _ in range(2):
                run_due_jobs()
                campaigns.pump_all()
            run_due_jobs()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(run).result()


@pytest.fixture
def set_up(clean_queue):
    site = SiteSettings.load()
    site.test_mode, site.marketing_sms_enabled = False, True
    site.twilio_service_marketing = "MG-test"
    site.sms_per_second = 100
    site.legal_name, site.postal_address = "King Heavy Equipment LLC", "1 Example Road, Jax FL"
    site.privacy_url = "https://example.com/privacy"
    site.terms_url = "https://example.com/terms"
    site.save()


@pytest.mark.parametrize("width", [1440, 390])
def test_opt_in_send_reply_stop_and_report(owner_page, page, errors, live_server, set_up, width):
    open_page, clean = owner_page
    shots = os.environ.get("SHOTS")
    height = 900 if width > 500 else 844
    page.set_viewport_size({"width": width, "height": height})

    def shot(name):
        # Only on request: in WebKit a screenshot adds a style that the strict CSP refuses.
        if shots:
            page.screenshot(path=f"{shots}/stage-d-{name}-{width}.png", full_page=True)

    owner = User.objects.get()
    for key, words in (
        (
            "sms_marketing",
            "Yes, text me offers from King Heavy Equipment, up to 4 a month. Message "
            "and data rates may apply. Reply STOP to cancel, HELP for help. Not needed to rent.",
        ),
        ("email_marketing", "Yes, email me news and offers. I can unsubscribe at any time."),
    ):
        consent.publish(ConsentText.objects.create(key=key, body=words), owner)

    with time_machine.travel(TEN_AM, tick=True):
        # A customer signs up on the public page.
        page.goto(f"{live_server.url}/offers")
        shot("signup")
        page.fill("#first_name", "Ann")
        page.fill("#last_name", "Example")
        page.fill("#phone", "(904) 555-0101")
        page.fill("#email", ANN_EMAIL)
        page.check("input[name=sms_box]")
        page.check("input[name=email_box]")
        page.get_by_role("button", name="Sign me up").click()
        page.get_by_text("Check your phone").wait_for()
        shot("signup-done")
        work()
        fake.reply(ANN, "YES")
        work()
        link = FakeCall.objects.get(to=ANN_EMAIL).body.split("Confirm here: ")[1].strip()
        page.goto(live_server.url + link[link.index("/c/") :])
        page.get_by_role("button", name="Yes, send me offers").click()
        page.get_by_text("You're signed up").wait_for()

        # Staff record a yes said at the counter; the customer confirms from their phone.
        bob = Contact.objects.create(first_name="Bob", source="towbook")
        add_method(bob, "phone", BOB)
        open_page(f"contacts/contact/{bob.pk}/opt-in/")
        page.locator("input[name=addresses]").check()
        page.locator("input[name=how][value=counter]").check()
        page.locator("input[name=said_yes]").check()
        shot("record-opt-in")
        page.get_by_role("button", name="Send confirmation").click()
        page.get_by_text("a confirmation is on its way").wait_for()
        work()
        fake.reply(BOB, "yes")
        work()
        cara = Contact.objects.create(first_name="Cara", source="towbook")
        add_method(cara, "phone", CARA)  # never said yes: left out
        assert ConsentState.objects.filter(channel="sms", status="confirmed").count() == 2

        # The owner writes the offer, checks it and sends it.
        open_page("messaging/campaign/add/")
        page.fill("#id_name", "Spring excavator offer")
        page.select_option("#id_channel", "sms")
        page.fill(
            "#id_body",
            "King Heavy: hi {first_name|there}, 10% off mini excavators this week. Reply to book.",
        )
        page.check("#id_everyone")
        shot("compose")
        page.locator("button[name=_save]").click()
        page.wait_for_url("**/review/")
        page.get_by_text("hi Ann").wait_for()
        shot("preview")
        send = page.locator("form:has(input[value=send])")
        send.locator("input[name=approved]").check()
        send.get_by_role("button", name="Send now").click()
        page.wait_for_load_state()
        work()
        campaign = Campaign.objects.get()
        assert campaign.status == "done"

        # Ann answers and rents; Bob says STOP.
        fake.reply(ANN, "How much for the 35P for a week?")
        fake.reply(BOB, "STOP")
        Lead.objects.create(phone=ANN, name="Ann Example", status="converted", rental_amount=1450)
        work()

        open_page(f"messaging/campaign/{campaign.pk}/review/")
        assert page.get_by_text("1 of 3").is_visible()
        shot("report")
        with page.expect_download() as download:
            page.get_by_text("Download every line (CSV)").click()
        assert download.value.suggested_filename == f"campaign-{campaign.pk}.csv"
        open_page("messaging/campaign/")
        shot("campaigns")
        open_page(f"messaging/inboundmessage/?campaign={campaign.pk}")
        shot("replies")
        page.locator("#result_list tbody a").first.click()
        page.wait_for_load_state()
        shot("reply")
        open_page("leads/spend/money/")
        assert page.get_by_text("Offers we sent").is_visible()
        shot("money")
        open_page("")
        shot("home")

    clean()
    assert errors == [] or shots  # screenshots add styles
