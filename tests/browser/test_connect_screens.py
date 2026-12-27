"""Connect your accounts in a real browser, at desktop and phone width."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from apps.core import secrets
from apps.core.models import Secret, SiteSettings

pytestmark = pytest.mark.browser
SHOTS = os.environ.get("SHOTS")


@pytest.mark.parametrize("width", [1280, 390])
def test_connect_your_accounts(width, page, owner_page, errors, live_server):
    open_page, clean = owner_page
    page.set_viewport_size({"width": width, "height": 900})

    def shot(name, *, full=True):
        if SHOTS:
            folder = Path(SHOTS)
            folder.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=folder / f"{name}-{width}.png", full_page=full)

    def fits():
        assert page.evaluate("document.documentElement.scrollWidth") <= width

    open_page("")
    link = page.locator(".portal-connect-link a")
    expect(link).to_be_visible()
    shot("home")
    link.click()
    expect(page.get_by_role("heading", name="Still missing")).to_be_visible()
    expect(page.get_by_text("does not start real sending")).to_be_visible()
    fits()
    clean()
    shot("connect-empty")

    company = page.locator("#company")
    company.get_by_label("Legal company name").fill("Example Rentals LLC")
    company.get_by_label("EIN").fill("123")
    company.get_by_role("button", name="Save Company").click()
    expect(company.get_by_text("Enter the EIN as NN-NNNNNNN").first).to_be_visible()
    shot("connect-ein-refused", full=False)
    company.get_by_label("EIN").fill("00-0000000")
    company.get_by_label("Postal address").fill("1 Example Road")
    company.get_by_label("Office phone").fill("904-555-0101")
    company.get_by_role("button", name="Save Company").click()
    expect(page.get_by_text("Company saved.")).to_be_visible()
    assert SiteSettings.load().ein == "00-0000000"
    clean()

    messenger = page.locator("#messenger")
    messenger.get_by_text("Make me a verify token").click()
    token = messenger.locator(".connect-token code").inner_text()
    assert len(token) >= 32
    messenger.get_by_label("Webhook verify token").fill(token)
    messenger.get_by_role("button", name="Save Facebook Messenger").click()
    expect(page.get_by_text("Facebook Messenger saved.")).to_be_visible()
    assert secrets.get(Secret.Name.META_VERIFY_TOKEN) == token
    box = page.locator("#messenger").get_by_label("Webhook verify token")
    expect(box).to_have_value("")
    assert token not in page.content()
    shot("connect-messenger-saved", full=False)
    fits()
    clean()
    shot("connect-filled")
    # The refused save above answers 200, so nothing may be in the console.
    assert errors == []
