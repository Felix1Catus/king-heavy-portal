"""The Messenger screens in a real browser, under the admin policy. Made-up people only."""

import pytest
from django.core.cache import cache
from django.test import Client
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.messenger.models import MessengerSettings, MessengerThread
from tests.conftest import enrol, totp_code

pytestmark = pytest.mark.browser

PASSWORD = "a-long-test-password"


def test_the_messenger_screens_work(page, live_server, errors):
    cache.clear()
    owner = User.objects.create_superuser("owner@example.com", PASSWORD)
    secret = enrol(owner)
    client = Client()
    client.force_login(owner)
    session = client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    thread = MessengerThread.objects.create(psid="4000111222")

    def open_page(path):
        page.goto(f"{live_server.url}/admin/messenger/{path}")

    def clean():
        assert page.evaluate("window.violations") == []

    open_page("messengersettings/")
    expect(page.get_by_text("/hooks/meta/messenger/")).to_be_visible()
    page.locator("select[name=mode]").select_option("testers")
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was changed successfully")).to_be_visible()
    assert MessengerSettings.load().mode == "testers"
    clean()

    open_page("messengersettings/1/change/")
    page.get_by_role("button", name="Set up the Page's menu").click()
    expect(page.get_by_text("Nothing was sent to Facebook")).to_be_visible()
    clean()

    open_page("messengerthread/")
    page.locator("input[name=_selected_action]").check()
    page.locator("select[name=action]").select_option("make_tester")
    page.get_by_role("button", name="Run").click()
    expect(page.get_by_text("even while test mode is on")).to_be_visible()
    clean()
    page.fill("input[name=password]", PASSWORD)
    page.fill("input[name=code]", totp_code(secret))
    page.get_by_role("button", name="Mark as tester").click()
    expect(page).to_have_url(f"{live_server.url}/admin/messenger/messengerthread/")
    clean()
    thread.refresh_from_db()
    assert thread.tester

    open_page(f"messengerthread/{thread.pk}/change/")
    expect(page.get_by_text("Messenger user …111222").first).to_be_visible()
    clean()
    assert errors == []
