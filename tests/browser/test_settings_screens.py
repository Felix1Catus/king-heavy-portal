"""A6, A7: settings, test list, test mode and provider keys in a real browser, admin policy."""

import pytest
from django.core.cache import cache
from django.test import Client
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.core.models import SiteSettings, TestAddress
from tests.conftest import enrol, totp_code

pytestmark = pytest.mark.browser

PASSWORD = "a-long-test-password"


def test_the_settings_screens_work(page, live_server, errors):
    cache.clear()
    owner = User.objects.create_superuser("owner@example.com", PASSWORD)
    secret = enrol(owner)
    client = Client()
    client.force_login(owner)
    session = client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])

    def open_page(path):
        page.goto(f"{live_server.url}/admin/core/{path}")

    def clean():
        assert page.evaluate("window.violations") == []

    def reauthenticate():
        page.fill("input[name=password]", PASSWORD)
        page.fill("input[name=code]", totp_code(secret))

    open_page("testaddress/add/")
    page.locator("select[name=channel]").select_option("sms")
    page.fill("input[name=address]", "(904) 555-0100")
    reauthenticate()
    clean()
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    assert TestAddress.objects.get().address == "+19045550100"

    open_page("sitesettings/")
    expect(page.get_by_text("SMS: FAKE").first).to_be_visible()
    clean()
    page.fill("input[name=alert_main_number]", "904 555 0100")
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was changed successfully")).to_be_visible()
    clean()
    assert SiteSettings.load().alert_main_number == "+19045550100"

    cache.clear()  # the code above may be used once
    open_page("sitesettings/test-mode/")
    switch = page.locator("input[name=test_mode]")
    expect(switch).to_be_checked()
    switch.uncheck()
    reauthenticate()
    clean()
    page.get_by_role("button", name="Save").click()
    expect(page).to_have_url(f"{live_server.url}/admin/core/sitesettings/1/change/")
    clean()
    assert SiteSettings.load().test_mode is False

    open_page("testaddress/")
    clean()

    key = "made-up-key-for-this-test"
    open_page("secret/add/")
    page.locator("select[name=name]").select_option("turnstile_secret")
    page.fill("input[name=value]", key)
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    page.get_by_role("link", name="Turnstile secret key").click()
    expect(page.locator("input[name=value]")).to_have_value("")
    assert key not in page.content()
    clean()
    assert errors == []
