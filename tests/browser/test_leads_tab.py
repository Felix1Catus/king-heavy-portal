"""The Leads tab in a real browser: the one-click buttons under the admin policy."""

import pytest
from playwright.sync_api import expect

from apps.leads.models import Lead

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("width", [1440, 390])
def test_mark_contacted_from_the_list_and_won_from_the_page(width, page, owner_page, errors):
    open_page, clean = owner_page
    lead = Lead.objects.create(name="Marcus Bell", phone="+19045550142")
    page.set_viewport_size({"width": width, "height": 900})
    open_page("leads/lead/")
    expect(page.get_by_text("Not contacted yet:")).to_be_visible()
    page.screenshot(path=f"test-results/leads-list-{width}.png", full_page=True)
    button = page.get_by_role("button", name="Mark contacted")
    box = button.bounding_box()
    assert box["x"] + box["width"] <= width  # no sideways scrolling to reach it
    button.click()
    expect(page.get_by_text("Marcus Bell: Contacted.")).to_be_visible()
    open_page(f"leads/lead/{lead.pk}/change/")
    page.screenshot(path=f"test-results/leads-page-{width}.png", full_page=True)
    page.get_by_role("button", name="Mark won").click()
    expect(page.get_by_text("Marcus Bell: Won.")).to_be_visible()
    lead.refresh_from_db()
    assert lead.status == "won"
    assert lead.first_contacted_at
    clean()
    assert errors == []
