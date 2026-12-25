"""The home page and its menu in a real browser: admin policy, desktop and phone."""

import pytest
from playwright.sync_api import expect

from apps.contacts.models import Contact

pytestmark = pytest.mark.browser


def test_a_phone_shows_the_name_of_every_page(page, owner_page, errors):
    open_page, clean = owner_page
    ann = Contact.objects.create(first_name="Marcus", last_name="Bell")
    page.set_viewport_size({"width": 390, "height": 844})
    for path in [
        "contacts/contact/",
        f"contacts/contact/{ann.pk}/change/",
        f"contacts/contact/{ann.pk}/history/",
        "imports/importbatch/add/",
    ]:
        open_page(path)
        name = page.locator(".portal-trail > :not(small)").last
        assert name.bounding_box()["width"] > 40, path
        # in full, not cut off
        assert name.evaluate("e => e.scrollWidth <= e.clientWidth"), path
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, path
    clean()
    assert errors == []


@pytest.mark.parametrize("width", [1440, 390])
def test_the_home_page_fits_and_the_menu_opens(width, page, owner_page, errors):
    open_page, clean = owner_page
    page.set_viewport_size({"width": width, "height": 900})
    open_page("")
    expect(page.locator("#web-chat-title")).to_be_visible()
    expect(page.locator("#campaigns-title")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    # our own stylesheet is in force
    assert page.locator(".portal-sections").evaluate("e => getComputedStyle(e).display") == "grid"
    menu = page.locator("#nav-sidebar-inner")
    contacts = menu.locator('a[href="/admin/contacts/contact/"]')
    keys = menu.locator('a[href="/admin/core/secret/"]')
    if width < 1280:
        expect(contacts).not_to_be_visible()
        page.get_by_role("button", name="Menu").click()
    expect(contacts).to_be_visible()
    expect(keys).not_to_be_visible()
    menu.get_by_role("heading", name="Settings").click()
    expect(keys).to_be_visible()
    clean()
    assert errors == []
