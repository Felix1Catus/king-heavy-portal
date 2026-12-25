"""A13 to A17: the data screens in a real browser, under the admin CSP policy."""

import time
from pathlib import Path

import pytest
from playwright.sync_api import expect

from apps.catalog.models import Attachment, Equipment, ZipCode
from apps.consent.models import Suppression
from apps.contacts.admin import ContactAdmin
from apps.contacts.models import Contact, Group
from apps.contacts.services import add_method
from apps.messaging.models import Template

pytestmark = pytest.mark.browser


def test_the_catalog_screens_work(page, owner_page, errors):
    open_page, clean = owner_page
    hammer, _ = Attachment.objects.get_or_create(code="hammer", defaults={"name": "Hammer"})
    ZipCode.objects.create(zip="32205", state="FL", city="Jacksonville")

    open_page("catalog/equipment/add/")
    page.fill("input[name=code]", "test-machine")
    page.fill("input[name=name]", "Test machine")
    page.locator("input[name=attachments]").first.check()
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    assert Equipment.objects.get(code="test-machine").attachments.count() == 1
    assert hammer

    open_page("catalog/price/add/")
    expect(page.locator("input[name=show_in_chat]")).not_to_be_checked()
    clean()

    open_page("catalog/zipcode/")
    expect(page.get_by_role("link", name="GeoNames")).to_be_visible()
    clean()
    assert errors == []


def test_the_template_screen_works(page, owner_page, errors):
    open_page, clean = owner_page
    open_page("messaging/template/add/")
    page.fill("input[name=name]", "Offer")
    page.locator("select[name=channel]").select_option("sms")
    page.locator("select[name=category]").select_option("marketing")
    page.fill("textarea[name=body]", "Hi {first_name|there}")
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    assert Template.objects.get(name="Offer").body == "Hi {first_name|there}"
    page.locator("#result_list").get_by_role("link", name="Offer", exact=True).click()
    expect(page.get_by_text("1 segment(s), GSM-7")).to_be_visible()
    clean()
    assert errors == []


def test_the_contact_page_saves_what_a_browser_cannot_show(page, owner_page, errors, monkeypatch):
    """A lone CR and tags with a quote or a line break, as imported from cells; Save twice."""
    open_page, clean = owner_page
    contact = Contact.objects.create(first_name="Ann", company="Lee\rRoofing", notes="gate\rcode")
    contact.tags.add('12" bucket', "VIP\nNet 30")
    add_method(contact, "phone", "9045550100")
    saved = page.get_by_text("was changed successfully")
    refused = page.get_by_text("changed since this page was opened")

    open_page(f"contacts/contact/{contact.pk}/change/")
    page.fill("textarea[name=notes]", "new note")
    page.locator('[name="_continue"]').click()
    expect(saved).to_be_visible()
    contact.refresh_from_db()
    assert contact.notes == "new note"
    assert sorted(contact.tags.names()) == ['12" bucket', "VIP\nNet 30"]
    clean()

    posts, save_model = [], ContactAdmin.save_model

    def slowly(*args):  # so that the second press comes while the first is being saved
        posts.append(1)
        time.sleep(0.5)
        save_model(*args)

    monkeypatch.setattr(ContactAdmin, "save_model", slowly)
    page.fill("input[name=methods-0-value]", "(904) 555-0111")
    page.evaluate("""() => {
        const save = document.querySelector('[name=_continue]');
        setTimeout(() => save.click(), 0);
        setTimeout(() => save.click(), 200);
    }""")
    page.wait_for_timeout(2_500)  # the second post's answer is the page left showing
    assert len(posts) == 2  # both presses reached the save
    expect(saved).to_be_visible()
    expect(refused).to_have_count(0)
    assert contact.methods.get().value == "+19045550111"
    clean()
    assert errors == []


def test_the_contact_screens_work(page, owner_page, errors, live_server):
    open_page, clean = owner_page
    group = Group.objects.create(name="Best")

    open_page("contacts/contact/add/")
    page.fill("input[name=first_name]", "Ann")
    page.fill("input[name=tags]", "vip")
    page.get_by_text("Add another Phone or email").click()
    page.locator("select[name=methods-0-kind]").select_option("phone")
    page.fill("input[name=methods-0-value]", "(904) 555-0100")
    clean()
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    ann = Contact.objects.get()
    assert ann.methods.get().value == "+19045550100"

    # The action bar: tag, group and export of the selected.
    page.locator("input[name=_selected_action]").first.check()
    page.locator("select[name=action]").select_option("add_to_group")
    page.locator("select[name=group]").select_option(str(group.pk))
    page.get_by_role("button", name="Run").click()
    expect(page.get_by_text("Added 1 contact(s) to Best.")).to_be_visible()
    clean()

    page.locator("input[name=_selected_action]").first.check()
    page.locator("select[name=action]").select_option("export_admin_action")
    page.get_by_role("button", name="Run").click()
    expect(page.get_by_text("Export 1 selected item.")).to_be_visible()
    clean()
    with page.expect_download() as download:
        page.get_by_role("button", name="Submit").click()
    assert "+19045550100" in Path(download.value.path()).read_text(encoding="utf-8-sig")
    clean()

    # The member picker loads people from the server.
    open_page(f"contacts/group/{group.pk}/change/")
    expect(page.locator(".select2-selection__choice")).to_contain_text("Ann")
    page.locator(".select2-selection").click()
    expect(page.locator(".select2-results__option").first).to_be_visible()
    clean()
    assert errors == []


def test_the_consent_screens_work(page, owner_page, errors):
    open_page, clean = owner_page

    open_page("consent/consenttext/add/")
    page.locator("select[name=key]").select_option("sms_quote")
    page.fill("textarea[name=body]", "Text me about my quote.")
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    page.locator("input[name=_selected_action]").check()
    page.locator("select[name=action]").select_option("publish_selected")
    page.get_by_role("button", name="Run").click()
    expect(page.get_by_text("Published Texts about a quote, version 1.")).to_be_visible()
    clean()

    open_page("contacts/contact/add/")
    page.fill("input[name=first_name]", "Ann")
    page.get_by_text("Add another Phone or email").click()
    page.locator("select[name=methods-0-kind]").select_option("phone")
    page.fill("input[name=methods-0-value]", "(904) 555-0100")
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    ann = Contact.objects.get()

    # Saving an untouched page writes nothing over what was added since it was opened. The browser
    # sends the line breaks of the notes, shown and hidden, as CR LF.
    Contact.objects.filter(pk=ann.pk).update(notes="first line\nsecond line")
    open_page(f"contacts/contact/{ann.pk}/change/")
    expect(page.locator("input[name=initial-notes]")).to_have_count(1)
    Contact.objects.filter(pk=ann.pk).update(notes="first line\nsecond line\nOWES for March")
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was changed successfully")).to_be_visible()
    clean()
    ann.refresh_from_db()
    assert (ann.first_name, ann.notes) == ("Ann", "first line\nsecond line\nOWES for March")

    # Do not contact asks first, then shows on the contact with its history.
    open_page(f"contacts/contact/{ann.pk}/change/")
    page.get_by_role("link", name="Do not contact", exact=True).click()
    expect(page.get_by_text("opted out of everything")).to_be_visible()
    clean()
    assert not Suppression.objects.exists()
    page.get_by_role("button", name="Do not contact").click()
    expect(page.get_by_text("1 contact(s) marked Do not contact.")).to_be_visible()
    expect(page.get_by_text("In force")).to_be_visible()
    clean()

    page.get_by_role("link", name="Lift Do not contact").click()
    page.fill("input[name=note]", "Marked by mistake")
    page.get_by_role("button", name="Lift Do not contact").click()
    expect(page.get_by_role("link", name="Do not contact", exact=True)).to_be_visible()
    clean()
    assert not Suppression.objects.active().exists()

    # An opt-out typed in by hand, then lifted.
    open_page("consent/suppression/add/")
    page.locator("select[name=channel]").select_option("email")
    page.fill("input[name=address]", "Ann@Example.com")
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    row = Suppression.objects.get(channel="email")
    open_page(f"consent/suppression/{row.pk}/change/")
    page.get_by_role("link", name="Lift this opt-out").click()
    page.fill("input[name=note]", "Asked for offers again")
    page.get_by_role("button", name="Lift the opt-out").click()
    expect(page.locator("#result_list")).to_be_visible()
    clean()
    assert not Suppression.objects.active().exists()
    assert errors == []


def test_merging_two_contacts_works(page, owner_page, errors):
    open_page, clean = owner_page
    ann = Contact.objects.create(first_name="Ann", last_name="Lee")
    add_method(ann, "phone", "9045550100")
    other = Contact.objects.create(first_name="Ann", company="Lee Landscaping")
    add_method(other, "email", "ann@example.com")

    open_page("contacts/contact/")
    for box in page.locator("input[name=_selected_action]").all():
        box.check()
    page.locator("select[name=action]").select_option("merge_selected")
    page.get_by_role("button", name="Run").click()
    expect(page.get_by_text("Which one is kept?")).to_be_visible()
    clean()
    page.locator(f"input[name=keep][value='{ann.pk}']").check()
    page.get_by_role("button", name="Merge").click()
    expect(page.get_by_text("Merged into Ann Lee.")).to_be_visible()
    expect(page.locator("input[name=methods-1-value]")).to_be_visible()
    clean()
    other.refresh_from_db()
    assert other.merged_into == ann
    assert errors == []
