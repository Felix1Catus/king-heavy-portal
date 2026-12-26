"""The alert screens in a real browser: the test button and the Google Ads note."""

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("width", [1440, 390])
def test_send_a_test_alert_and_find_the_google_ads_address(width, page, owner_page, errors):
    open_page, clean = owner_page
    page.set_viewport_size({"width": width, "height": 900})
    open_page("leads/alert/")
    page.get_by_role("button", name="Send test alert").click()
    expect(page.get_by_text("Test alert queued to your email")).to_be_visible()
    clean()
    open_page("core/secret/")
    expect(page.get_by_text("/hooks/google-ads/lead-form/")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    open_page("")
    expect(page.get_by_text("Live: try it on a practice page")).to_be_visible()
    page.screenshot(path=f"test-results/home-alerts-{width}.png", full_page=True)
    clean()
    assert errors == []
