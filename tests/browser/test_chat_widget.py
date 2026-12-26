"""B10: the chat on a phone, inside a page from another origin, through widget.js."""

import os
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from axe_playwright_python.sync_playwright import Axe
from django.utils import timezone
from playwright.sync_api import expect

from apps.consent.models import ConsentText
from apps.core.models import SiteSettings
from apps.leads.models import Lead

pytestmark = [
    pytest.mark.browser,
    pytest.mark.django_db(transaction=True, serialized_rollback=True),
]


def day(days):
    return f"{timezone.localdate() + timedelta(days=days):%Y-%m-%d}T09:00"


def painted(page):
    """Chromium drops a tap on a frame from another site that it has only just drawn."""
    expect(page.frame_locator("iframe[title=Chat]").locator("body.ready")).to_be_visible()
    page.wait_for_timeout(500)


def shot(page, name):
    """SHOTS=<folder> saves what the phone shows, to look at."""
    if folder := os.environ.get("SHOTS"):
        page.screenshot(path=f"{folder}/{name}.png")


@pytest.fixture
def phone(browser, playwright):
    # Headless Chromium lays a frame from another site out at a third of its size when the
    # screen has three pixels to the point, so this phone has one.
    context = browser.new_context(**{**playwright.devices["iPhone 13"], "device_scale_factor": 1})
    page = context.new_page()
    page.problems = []
    page.on("pageerror", lambda error: page.problems.append(str(error)))
    page.on(
        "console",
        lambda m: m.type == "error" and "favicon" not in m.text and page.problems.append(m.text),
    )
    page.route("**/favicon.ico", lambda route: route.fulfill(status=204))
    yield page
    context.close()


@pytest.fixture
def website(live_server):
    """A page of the website, served from another origin, with the call link and the script tag.

    A real server: Chromium will not let an intercepted page load from this machine.
    """
    html = f"""<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Website</title><h1>Equipment rental</h1>
<a id="khe-call" href="tel:+19045550100">Call (904) 555-0100</a>
<script>window.leads = [];
addEventListener("khe-chat:lead", (e) => leads.push(e.detail.ref));</script>
<script async src="{live_server.url}/chat/widget.js" data-fallback="khe-call"></script>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    site = SiteSettings.load()
    site.office_phone = "+19045550100"
    site.frame_ancestors = [address]
    site.save()
    yield address
    server.shutdown()
    server.server_close()


def test_a_visitor_chats_on_a_phone(phone, website):
    ConsentText.objects.create(
        key=ConsentText.Key.SMS_QUOTE,
        version=1,
        body="Text me about this quote request. (Test wording.)",
        published_at=timezone.now(),
    )
    phone.goto(f"{website}/landing?utm_source=google&utm_medium=cpc&gclid=TEST-1")
    launch = phone.get_by_role("button", name="Get a quote")
    expect(launch).to_be_visible()
    # A later page of the site: the advert is still remembered.
    phone.goto(f"{website}/rentals")
    shot(phone, "1-website")
    launch.click()
    panel = phone.get_by_role("dialog")
    expect(panel).to_be_visible()
    box = panel.bounding_box()
    assert (box["x"], box["y"], box["width"]) == (0, 0, 390)
    assert box["height"] == phone.viewport_size["height"]
    frame = phone.frame_locator("iframe[title=Chat]")

    def click(button):
        frame.locator("#screen").evaluate("(e) => (e.dataset.old = 1)")
        button.click()
        expect(frame.locator("#screen[data-old]")).to_have_count(0)  # the next one is there

    def press(name):
        click(frame.get_by_role("button", name=name, exact=True))

    def answer(text):
        frame.locator("#answer").fill(text)
        click(frame.locator("button.primary"))

    expect(frame.locator(".bot").first).to_contain_text("Sure thing")
    painted(phone)
    shot(phone, "2-start")
    press("317G")
    frame.get_by_role("checkbox", name="Rock grapple").check()
    shot(phone, "3-attachments")
    press("Continue")
    press("No, machine only")
    press("Delivery")
    answer("32256")
    shot(phone, "4-date")
    answer(day(3))
    answer(day(5))
    answer("Pat Example")
    answer("12")
    expect(frame.get_by_role("alert")).to_contain_text("Enter a US phone number")
    shot(phone, "5-bad-phone")
    answer("(904) 555-0142")
    expect(frame.locator(".visitor").last).to_contain_text("555-0142")

    # A reload of the website page: the same chat comes back.
    phone.reload()
    launch.click()
    expect(frame.locator(".visitor").last).to_contain_text("555-0142")
    answer("pat@example.com")
    press("Skip")
    expect(frame.get_by_role("checkbox")).not_to_be_checked()
    frame.get_by_role("checkbox").check()
    shot(phone, "6-consent")
    press("Continue")
    expect(frame.get_by_role("button", name="Confirm")).to_be_visible()
    shot(phone, "7-summary")
    assert phone.evaluate("leads.length") == 0
    press("Confirm")
    expect(frame.get_by_role("button", name="Start a new request")).to_be_visible()
    phone.wait_for_function("window.leads.length === 1")
    shot(phone, "8-done")

    assert phone.problems == [] or os.environ.get("SHOTS")  # screenshots add styles
    inner = phone.frames[1]
    results = Axe().run(inner)
    assert results.violations_count == 0, results.generate_report()
    assert inner.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    lead = Lead.objects.get()
    assert lead.complete
    assert lead.phone == "+19045550142"
    assert lead.tracking == {"utm_source": "google", "utm_medium": "cpc", "gclid": "TEST-1"}
    assert lead.page_url == f"{website}/rentals"

    press("Start a new request")
    expect(frame.get_by_role("button", name="317G")).to_be_visible()
    frame.locator("body.ready").press("Escape")
    expect(panel).to_be_hidden()
    expect(launch).to_be_focused()


def test_a_broken_request_offers_to_try_again_and_the_phone(phone, website):
    phone.goto(f"{website}/landing")
    phone.get_by_role("button", name="Get a quote").click()
    frame = phone.frame_locator("iframe[title=Chat]")
    painted(phone)
    phone.route("**/chat/start", lambda route: route.abort())
    frame.get_by_role("button", name="317G").click()
    bar = frame.locator("#bar")
    expect(bar).to_contain_text("(904) 555-0100")
    shot(phone, "9-failed")
    phone.unroute("**/chat/start")
    frame.get_by_role("button", name="Try again").click()
    expect(frame.get_by_role("checkbox", name="Rock grapple")).to_be_visible()
    expect(bar).to_be_hidden()


def test_a_portal_that_does_not_answer_leaves_the_phone(phone, website, live_server):
    phone.clock.install()
    phone.route(f"{live_server.url}/chat/frame**", lambda route: route.abort())
    phone.goto(f"{website}/landing")
    phone.get_by_role("button", name="Get a quote").click()
    phone.clock.run_for(9000)
    link = phone.get_by_role("dialog").get_by_role("link", name="Call (904) 555-0100")
    expect(link).to_be_visible()
    shot(phone, "10-down")


def test_the_portal_test_page(phone, live_server):
    phone.goto(f"{live_server.url}/chat/test")
    phone.get_by_role("button", name="Get a quote").click()
    frame = phone.frame_locator("iframe[title=Chat]")
    frame.get_by_role("button", name="Talk to a person").click()
    frame.locator("#answer").fill("904-555-0143")
    frame.get_by_role("button", name="Send").click()
    expect(phone.locator("#lead-event")).to_contain_text("Lead event fired")
    assert Lead.objects.get().wants_person
    assert phone.problems == []
