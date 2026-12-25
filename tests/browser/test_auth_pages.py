"""The pages django-allauth draws (sign-in, two-factor, password, sign-out): styled by one static
file under the strict policy, on a desk screen and on a phone, with their forms still working.
"""

import pytest
from django.core.cache import cache
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.core import csp
from tests.conftest import totp_code

pytestmark = pytest.mark.browser

PASSWORD = "a-long-test-password"
SCREENS = {"desk": {"width": 1280, "height": 800}, "phone": {"width": 360, "height": 740}}


@pytest.mark.parametrize("screen", SCREENS)
def test_the_sign_in_pages_are_styled_and_still_work(page, live_server, errors, screen):
    cache.clear()
    User.objects.create_superuser("owner@example.com", PASSWORD)
    page.set_viewport_size(SCREENS[screen])

    def visit(path):
        response = page.goto(f"{live_server.url}{path}")
        assert response.headers["content-security-policy"] == csp.STRICT

    def sound(heading):
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        page.wait_for_load_state("load")  # a click returns before the stylesheet has arrived
        assert page.evaluate("window.violations") == []
        # The stylesheet arrived and applies, and nothing is wider than the screen.
        card = "getComputedStyle(document.querySelector('main')).borderTopStyle"
        assert page.evaluate(card) == "solid"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    def submit(button, **fields):
        for name, value in fields.items():
            page.fill(f"input[name={name}]", value)
        page.get_by_role("button", name=button, exact=True).click()

    visit("/accounts/password/reset/")
    sound("Password Reset")
    visit("/accounts/login/")
    sound("Sign In")
    submit("Sign In", login="owner@example.com", password=PASSWORD)

    # Setting up the authenticator app: the password once more, then the code.
    sound("Confirm Access")
    submit("Confirm", password=PASSWORD)
    sound("Activate Authenticator App")
    assert page.locator("main img").evaluate("image => image.naturalWidth > 0")
    # A phone cannot scan its own screen: the whole secret is in sight, to be typed or copied.
    field = page.locator("#authenticator_secret")
    assert field.evaluate("input => input.scrollWidth <= input.clientWidth")
    secret = field.input_value()
    submit("Activate", code=totp_code(secret))
    sound("Recovery Codes")
    page.get_by_role("link", name="Continue to the portal").click()
    expect(page).to_have_url(f"{live_server.url}/admin/")
    visit("/accounts/2fa/")
    expect(page.get_by_role("link", name="Back to the portal")).to_be_visible()

    page.get_by_role("link", name="Sign Out").click()
    sound("Sign Out")
    submit("Sign Out")

    sound("Sign In")
    submit("Sign In", login="owner@example.com", password=PASSWORD)
    sound("Two-Factor Authentication")
    cache.clear()  # a code is taken once, and this may be the half minute it was enrolled in
    submit("Sign In", code=totp_code(secret))
    expect(page).to_have_url(f"{live_server.url}/admin/")

    visit("/accounts/password/change/")
    sound("Change Password")
    assert errors == []


@pytest.mark.parametrize("screen", SCREENS)
def test_setting_up_the_app_can_be_skipped(page, live_server, errors, screen):
    cache.clear()
    User.objects.create_superuser("owner@example.com", PASSWORD)
    page.set_viewport_size(SCREENS[screen])
    page.goto(f"{live_server.url}/admin/")
    page.fill("input[name=login]", "owner@example.com")
    page.fill("input[name=password]", PASSWORD)
    page.get_by_role("button", name="Sign In", exact=True).click()

    # On the first page of the set-up, the password once more.
    expect(page.get_by_role("heading", name="Confirm Access")).to_be_visible()
    page.get_by_role("button", name="Skip for now").click()
    expect(page).to_have_url(f"{live_server.url}/admin/")
    page.wait_for_load_state("load")
    assert page.evaluate("window.violations") == []

    # It is still on offer, from the account menu at the foot of the sidebar.
    # The icons are a web font: until it is in, each is a long word and the header can still move.
    page.evaluate("document.fonts.ready.then(() => true)")
    toggle = page.locator(".material-symbols-outlined:visible", has_text="left_panel_open")
    toggle.click()
    expect(page.get_by_role("button", name="Menu")).to_contain_text("left_panel_close")
    account = page.locator("#nav-sidebar").get_by_text("owner@example.com").first
    # Say what hides it, if something does: size and style of the name and each box around it.
    boxes = """node => {
      const out = [];
      for (; node && node !== document.body; node = node.parentElement) {
        const box = node.getBoundingClientRect(), style = getComputedStyle(node);
        const name = node.id || node.className.toString().slice(0, 60);
        out.push([node.tagName, name, box.x, box.y, box.width, box.height,
          style.display, style.visibility]);
      }
      return [document.fonts.status, out];
    }"""
    page.wait_for_timeout(1000)
    if not account.is_visible():
        for row in account.evaluate(boxes)[1]:
            print("BOX", row)
        print(
            "MENU",
            page.get_by_role("button", name="Menu").inner_text(),
            page.viewport_size,
            page.evaluate(
                "[innerWidth, document.documentElement.clientWidth, "
                "matchMedia('(min-width: 80rem)').matches]"
            ),
        )
    assert account.is_visible()
    account.click()
    page.get_by_role("link", name="Two-factor authentication").click()
    expect(page).to_have_url(f"{live_server.url}/accounts/2fa/")
    assert errors == []
