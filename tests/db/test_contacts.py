"""A15: contacts, their phones and emails, search, groups and the export."""

import csv
import io
import threading
from html.parser import HTMLParser

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction
from taggit.models import Tag

from apps.consent.models import Suppression
from apps.contacts.admin import ContactAdmin
from apps.contacts.export import safe_cell
from apps.contacts.filters import UnknownFilter, group_contacts, search
from apps.contacts.models import Contact, ContactMethod, Group
from apps.contacts.services import (
    add_method,
    delete_method,
    do_not_contact,
    merge,
    save_method,
)
from apps.core.models import ActivityEvent

pytestmark = pytest.mark.django_db

CONTACTS = "/admin/contacts/contact/"
GROUPS = "/admin/contacts/group/"
EXPORT = f"{CONTACTS}export/"


def make(first="Ann", last="Lee", phone=None, email=None, tags=(), **fields):
    contact = Contact.objects.create(first_name=first, last_name=last, **fields)
    if phone:
        add_method(contact, "phone", phone)
    if email:
        add_method(contact, "email", email)
    if tags:
        contact.tags.add(*tags)
    return contact


def form_data(*methods, initial=(), **fields):
    """A post of the contact page: `methods` are (kind, value), after the stored `initial` ones."""
    data = {
        "first_name": "Ann",
        "last_name": "Lee",
        "company": "",
        "source": "manual",
        "tags": "",
        "notes": "",
        "methods-TOTAL_FORMS": str(len(initial) + len(methods)),
        "methods-INITIAL_FORMS": str(len(initial)),
        "methods-MIN_NUM_FORMS": "0",
        "methods-MAX_NUM_FORMS": "1000",
    }
    data |= fields
    for n, method in enumerate(initial):
        data |= {
            f"methods-{n}-id": method.pk,
            f"methods-{n}-contact": method.contact_id,
            f"methods-{n}-kind": method.kind,
            f"methods-{n}-value": method.value,
        }
    for n, (kind, value) in enumerate(methods, start=len(initial)):
        data |= {f"methods-{n}-kind": kind, f"methods-{n}-value": value}
    return data


def inline_errors(response):
    assert response.status_code == 200, "the page should be shown again"
    formset = response.context["inline_admin_formsets"][0].formset
    return str(formset.errors) + str(formset.non_form_errors())


def methods_of(contact):
    return list(contact.methods.order_by("pk").values_list("kind", "value", "is_primary"))


def test_a_number_or_address_belongs_to_one_contact_once():
    make(phone="904 555 0100", email="Ann@Example.com")
    other = make("Bo")
    for kind, value in [("phone", "(904) 555-0100"), ("email", "ann@example.com.")]:
        with pytest.raises(ValidationError):
            add_method(other, kind, value)
    with pytest.raises(IntegrityError), transaction.atomic():
        ContactMethod.objects.create(contact=other, kind="phone", value="+19045550100")
    assert methods_of(other) == []


def test_values_are_stored_normalised_and_what_was_typed_is_kept():
    contact = make(phone="(904) 555-0100 ext. 7", email=" <Ann+Jobs@Example.COM>, ")
    phone, email = contact.methods.order_by("pk")
    assert (phone.value, phone.raw) == ("+19045550100", "(904) 555-0100 ext. 7")
    assert email.value == "ann+jobs@example.com"


@pytest.mark.parametrize(("kind", "typed"), [("phone", "call me"), ("email", "ann@")])
def test_what_cannot_be_read_is_refused(kind, typed):
    with pytest.raises(ValidationError):
        add_method(make(), kind, typed)


def test_the_first_of_each_kind_is_primary_and_the_next_takes_over():
    contact = make(phone="9045550100", email="a@example.com")
    add_method(contact, "phone", "9045550101")
    assert [primary for *_, primary in methods_of(contact)] == [True, True, False]
    delete_method(contact.methods.get(value="+19045550100"))
    assert methods_of(contact) == [
        ("email", "a@example.com", True),
        ("phone", "+19045550101", True),
    ]


def test_a_manager_adds_and_edits_a_contact_on_screen(client, sign_in):
    manager = sign_in("Manager")
    data = form_data(("phone", "904-555-0100"), tags="vip, roofer")
    assert client.post(f"{CONTACTS}add/", data).status_code == 302
    contact = Contact.objects.get()
    assert sorted(contact.tags.names()) == ["roofer", "vip"]
    assert methods_of(contact) == [("phone", "+19045550100", True)]

    stored = list(contact.methods.all())
    data = form_data(("email", "Ann@example.com"), initial=stored, company="Lee Roofing")
    data["methods-0-value"] = "904 555 0102"
    assert client.post(f"{CONTACTS}{contact.pk}/change/", data).status_code == 302
    assert methods_of(contact) == [
        ("phone", "+19045550102", True),
        ("email", "ann@example.com", True),
    ]
    assert contact.methods.get(kind="phone").raw == "904 555 0102"
    assert LogEntry.objects.get_for_object(contact).first().actor == manager


def save_after(monkeypatch, meanwhile):
    """Somebody else's `meanwhile` lands between the page's read of the contact and its save."""
    real = ContactAdmin.save_form

    def save_form(self, request, form, change):
        meanwhile()
        return real(self, request, form, change)

    monkeypatch.setattr(ContactAdmin, "save_form", save_form)


def test_saving_the_page_keeps_a_do_not_contact_made_meanwhile(client, sign_in, monkeypatch):
    manager = sign_in("Manager")
    contact = make(phone="904 555 0100")
    save_after(monkeypatch, lambda: do_not_contact(contact, manager))
    stored = list(contact.methods.all())
    data = form_data(("email", "ann@example.com"), initial=stored, company="Lee Roofing")
    assert client.post(f"{CONTACTS}{contact.pk}/change/", data).status_code == 302
    contact.refresh_from_db()
    assert contact.company == "Lee Roofing"
    assert (contact.do_not_contact_by, bool(contact.do_not_contact_at)) == (manager, True)
    stopped = Suppression.objects.active().values_list("address", flat=True)
    assert sorted(stopped) == ["+19045550100", "ann@example.com"]  # the added one too


def test_saving_the_page_keeps_a_merge_made_meanwhile(client, sign_in, monkeypatch):
    manager = sign_in("Manager")
    contact, keeper = make(), make("Bo")
    save_after(monkeypatch, lambda: merge(keeper, contact, manager))
    data = form_data(company="Lee Roofing")
    assert client.post(f"{CONTACTS}{contact.pk}/change/", data).status_code == 302
    contact.refresh_from_db()
    assert contact.merged_into == keeper


class _Fields(HTMLParser):
    """What a browser would send back if Save were pressed on the page as it is."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.data, self.inside, self.textarea, self.select = {}, False, None, None

    def feed(self, data):
        # A browser reads CR LF and a lone CR of a page as one line break.
        super().feed(data.replace("\r\n", "\n").replace("\r", "\n"))

    def handle_starttag(self, tag, attrs):
        # A browser sends every line break of every value as CR LF, hidden ones too.
        attrs = {key: (value or "").replace("\n", "\r\n") for key, value in attrs}
        if tag == "input" and attrs.get("type") == "text":
            attrs["value"] = attrs.get("value", "").replace("\r\n", "")  # a text box keeps none
        if tag == "form":
            self.inside = attrs.get("id") == "contact_form"
        name = attrs.get("name")
        if not self.inside or "__prefix__" in (name or ""):
            return
        if tag == "input" and name and attrs.get("type") not in ("submit", "checkbox", "button"):
            self.data[name] = attrs.get("value") or ""
        elif tag == "textarea":
            self.textarea, self.data[name] = name, ""
        elif tag == "select":
            self.select = name
        elif tag == "option" and self.select:
            if "selected" in attrs or self.select not in self.data:
                self.data[self.select] = attrs.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "textarea" and self.textarea:
            # The first line break belongs to the markup, and every one is sent as CR LF.
            text = self.data[self.textarea].removeprefix("\n")
            self.data[self.textarea] = text.replace("\n", "\r\n")
            self.textarea = None
        elif tag == "select":
            self.select = None
        elif tag == "form":
            self.inside = False

    def handle_data(self, data):
        if self.textarea:
            self.data[self.textarea] += data


def page_fields(client, contact):
    fields = _Fields()
    fields.feed(client.get(f"{CONTACTS}{contact.pk}/change/").content.decode())
    assert fields.data["first_name"] == contact.first_name
    return fields.data


def save(client, contact, data):
    return client.post(f"{CONTACTS}{contact.pk}/change/", data)


def test_saving_an_untouched_page_changes_nothing_in_the_notes(client, sign_in, monkeypatch):
    manager = sign_in("Manager")
    contact = make(notes="first line\nsecond line", tags=["vip"])
    other = make("Bo", notes="OWES for March")
    fields = page_fields(client, contact)
    assert save(client, contact, fields).status_code == 302
    contact.refresh_from_db()
    assert contact.notes == "first line\nsecond line"  # not CR LF

    save_after(monkeypatch, lambda: merge(contact, other, manager))  # while it is being saved
    assert save(client, contact, page_fields(client, contact)).status_code == 302
    contact.refresh_from_db()
    assert contact.notes == "first line\nsecond line\n\nOWES for March"


def test_saving_an_older_page_keeps_what_a_merge_and_others_added(client, sign_in):
    manager = sign_in("Manager")
    contact = make(first="", last="Lee", phone="9045550100", tags=["vip"])
    other = make("Bo", company="Gone LLC", notes="OWES for March")
    fields = page_fields(client, contact)  # opened before all of this:
    merge(contact, other, manager)
    contact.tags.add("roofer")
    fields = fields | {"source": "chat"}
    assert save(client, contact, fields).status_code == 302
    contact.refresh_from_db()
    assert (contact.first_name, contact.company, contact.notes, contact.source) == (
        "Bo",
        "Gone LLC",
        "OWES for March",
        "chat",
    )
    assert sorted(contact.tags.names()) == ["roofer", "vip"]


def test_the_page_still_edits_tags_and_notes(client, sign_in):
    sign_in("Manager")
    contact = make(notes="old", tags=["vip"])
    fields = page_fields(client, contact) | {"tags": "roofer, late payer", "notes": "new\r\nline"}
    assert save(client, contact, fields).status_code == 302
    contact.refresh_from_db()
    assert contact.notes == "new\nline"
    assert sorted(contact.tags.names()) == ["late payer", "roofer"]
    assert save(client, contact, page_fields(client, contact) | {"tags": ""}).status_code == 302
    assert not contact.tags.exists()


@pytest.mark.parametrize(
    ("field", "typed", "meanwhile"),
    [
        ("notes", "gate code 12", lambda c: Contact.objects.filter(pk=c.pk).update(notes="OWES")),
        ("company", "Lee LLC", lambda c: Contact.objects.filter(pk=c.pk).update(company="Roofs")),
        ("tags", "vip, mine", lambda c: c.tags.add("theirs")),
    ],
)
def test_editing_what_somebody_else_changed_is_refused(client, sign_in, field, typed, meanwhile):
    sign_in("Manager")
    contact = make(tags=["vip"])
    fields = page_fields(client, contact) | {field: typed}
    meanwhile(contact)
    before = (Contact.objects.values().get(pk=contact.pk), sorted(contact.tags.names()))
    response = save(client, contact, fields)
    for _ in range(2):  # and again from the page shown with the error
        assert response.status_code == 200
        assert "changed since this page was opened" in response.content.decode()
        assert (Contact.objects.values().get(pk=contact.pk), sorted(contact.tags.names())) == before
        shown = _Fields()
        shown.feed(response.content.decode())
        response = save(client, contact, shown.data)
    assert save(client, contact, page_fields(client, contact) | {field: typed}).status_code == 302


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_merge_made_while_the_page_is_saved_waits_for_the_save(client, sign_in, monkeypatch):
    manager = sign_in("Manager")
    contact, other = make(notes="old"), make("Bo", notes="OWES for March")
    finished = threading.Event()

    def merge_elsewhere():
        try:
            merge(contact, other, manager)
            finished.set()
        finally:
            connections.close_all()

    thread = threading.Thread(target=merge_elsewhere)
    seen = []

    def during_the_save():
        thread.start()
        seen.append(finished.wait(1.0))

    save_after(monkeypatch, during_the_save)
    fields = page_fields(client, contact) | {"notes": "typed by hand"}
    assert save(client, contact, fields).status_code == 302
    thread.join(timeout=30)
    assert seen == [False]  # it had to wait
    contact.refresh_from_db()
    assert contact.notes == "typed by hand\n\nOWES for March"


def test_an_older_page_does_not_put_back_a_corrected_number(client, sign_in):
    sign_in("Manager")
    contact = make(phone="9045550100", email="ann@example.com")
    fields = page_fields(client, contact)
    number = contact.methods.get(kind="phone")
    number.value = "+19045550199"  # somebody corrects it while the page is open
    save_method(number)
    fields = fields | {"company": "Lee Roofing"}
    assert save(client, contact, fields).status_code == 302
    contact.refresh_from_db()
    assert contact.company == "Lee Roofing"
    assert contact.methods.get(kind="phone").value == "+19045550199"
    assert contact.methods.get(kind="email").value == "ann@example.com"


@pytest.mark.parametrize("edit", [{"methods-0-value": "904 555 0111"}, {"methods-0-DELETE": "on"}])
def test_an_older_page_cannot_change_a_number_corrected_meanwhile(client, sign_in, edit):
    sign_in("Manager")
    contact = make(phone="9045550100")
    fields = page_fields(client, contact)
    number = contact.methods.get()
    number.value = "+19045550199"
    save_method(number)
    response = save(client, contact, fields | edit)
    assert "changed since this page was opened" in inline_errors(response)
    assert methods_of(contact) == [("phone", "+19045550199", True)]


def test_an_old_number_given_to_somebody_else_does_not_block_the_older_page(client, sign_in):
    sign_in("Manager")
    contact = make(phone="9045550100")
    fields = page_fields(client, contact)
    number = contact.methods.get()
    number.value = "+19045550199"
    save_method(number)
    make("Bo", phone="9045550100")  # the old number was theirs all along
    assert save(client, contact, fields | {"company": "Lee Roofing"}).status_code == 302
    assert methods_of(contact) == [("phone", "+19045550199", True)]


def test_the_page_still_edits_and_removes_its_own_numbers(client, sign_in):
    sign_in("Manager")
    contact = make(phone="9045550100", email="ann@example.com")
    fields = page_fields(client, contact)
    assert fields["initial-methods-1-value"] == "+19045550100"  # rows are email, then phone
    edit = {"methods-1-value": "904 555 0111", "methods-0-DELETE": "on"}
    assert save(client, contact, fields | edit).status_code == 302
    assert methods_of(contact) == [("phone", "+19045550111", True)]


@pytest.mark.parametrize(
    "tags", [['12" bucket'], ['24" auger', "vip"], ["VIP\nNet 30"], ["two\r\nlines", "a,b"]]
)
def test_a_tag_that_a_text_box_cannot_hold_does_not_block_the_page(client, sign_in, tags):
    sign_in("Manager")
    contact = make(tags=tags)
    stored = sorted(contact.tags.names())
    assert save(client, contact, page_fields(client, contact)).status_code == 302
    edit = page_fields(client, contact) | {"company": "Acme"}
    assert save(client, contact, edit).status_code == 302
    contact.refresh_from_db()
    assert (contact.company, sorted(contact.tags.names())) == ("Acme", stored)  # not rewritten

    older = page_fields(client, contact) | {"tags": "mine"}
    contact.tags.add("theirs")  # and somebody else's tag is still not written over
    assert "changed since this page" in save(client, contact, older).content.decode()
    for typed, left in (("fleet", ["fleet"]), ("", [])):
        edit = page_fields(client, contact) | {"tags": typed}
        assert save(client, contact, edit).status_code == 302
        assert list(contact.tags.names()) == left


@pytest.mark.parametrize("stored", ["gate 12\rcall first", "gate 12\r\r\ncall first", "a\r"])
def test_a_lone_carriage_return_does_not_block_the_page(client, sign_in, stored):
    sign_in("Manager")
    contact = make(notes=stored, company="Lee\rRoofing")
    assert save(client, contact, page_fields(client, contact)).status_code == 302
    contact.refresh_from_db()
    assert contact.notes == stored  # nothing was typed in it
    fields = page_fields(client, contact)
    edit = fields | {"notes": fields["notes"] + " more"}
    assert save(client, contact, edit).status_code == 302
    contact.refresh_from_db()
    assert contact.notes.endswith(" more")
    assert "\r" not in contact.notes


@pytest.mark.parametrize(
    "edit",
    [
        {"methods-1-value": "(904) 555-0111"},
        {"methods-1-value": "904.555.0111 ext 4"},
        {"methods-0-value": "Ann.New@Example.com"},
        {"methods-0-value": "<Ann.New@example.com>"},
        {"last_name": " Changed "},
        {"tags": "fleet,vip"},
        {"notes": "a\r\nb  "},
    ],
)
def test_save_pressed_twice_is_not_taken_for_a_change_by_somebody_else(client, sign_in, edit):
    sign_in("Manager")
    contact = make(phone="9045550100", email="ann@example.com", tags=["vip"])
    fields = page_fields(client, contact) | edit
    assert save(client, contact, fields).status_code == 302
    again = save(client, contact, fields)  # the second press sends the same page
    assert again.status_code == 302, again.content.decode().count("changed since this page")


def test_a_contact_with_hundreds_of_numbers_and_addresses_can_be_saved(client, sign_in):
    """Each row posts 6 fields, and Django refuses more than 1,000 unless told otherwise."""
    sign_in("Manager")
    contact = make(company="Fleet Co")
    ContactMethod.objects.bulk_create(
        ContactMethod(contact=contact, kind="email", value=f"p{n}@example.com", is_primary=not n)
        for n in range(400)
    )
    edit = page_fields(client, contact) | {"last_name": "Edited"}
    assert len(edit) > 2_400
    assert save(client, contact, edit).status_code == 302
    contact.refresh_from_db()
    assert (contact.last_name, contact.methods.count()) == ("Edited", 400)


def test_the_screen_refuses_a_number_twice(client, sign_in):
    sign_in("Manager")
    twice = form_data(("phone", "904-555-0100"), ("phone", "(904) 555 0100"))
    assert "entered twice" in inline_errors(client.post(f"{CONTACTS}add/", twice))
    make("Bo", phone="9045550100")
    taken = form_data(("phone", "1 904 555 0100"))
    assert "already has this number" in inline_errors(client.post(f"{CONTACTS}add/", taken))
    assert Contact.objects.count() == 1


@pytest.mark.parametrize(
    "term",
    [
        "(904) 555-0100",
        "1-904-555-0100",
        "5550100",
        "ann@exam",
        "ann lee",
        "Lee Ann",
        "roofing",
        "Anne",  # one letter off
    ],
)
def test_search_finds_a_contact(term):
    ann = make(phone="9045550100", email="ann@example.com", company="Lee Roofing")
    make("Bo", "Park", phone="9045550177", email="bo@example.com")
    assert list(search(Contact.objects.all(), term)) == [ann]


def test_search_is_what_the_screen_and_the_member_picker_use(client, sign_in):
    sign_in("Manager")
    make(phone="9045550100")
    make("Bo", "Park")
    page = client.get(CONTACTS, {"q": "(904) 555 0100"}).context["cl"]
    assert [c.first_name for c in page.result_list] == ["Ann"]
    found = client.get(
        "/admin/autocomplete/",
        {"app_label": "contacts", "model_name": "group", "field_name": "members", "term": "Bo"},
    ).json()
    assert [row["text"] for row in found["results"]] == ["Bo Park"]


def test_a_group_holds_its_members_and_whoever_its_filter_matches():
    member = make("Ann")
    tagged = make("Bo", tags=["VIP"])
    emailed = make("Cy", tags=["vip"], email="cy@example.com")
    make("Di")
    group = Group.objects.create(name="Best")
    group.members.add(member)
    assert list(group_contacts(group)) == [member]  # no filter adds nobody, not everybody
    group.filter_params = {"tag": "vip"}
    assert set(group_contacts(group)) == {member, tagged, emailed}
    group.filter_params = {"tag": "vip", "has_email": "true"}
    assert set(group_contacts(group)) == {member, emailed}
    group.filter_params = {"has_email": "false", "source": "manual", "tag": ""}
    assert {c.first_name for c in group_contacts(group)} == {"Ann", "Bo", "Di"}


@pytest.mark.parametrize(
    "params",
    [
        {"tags": "vip"},  # no such name
        {"has_email": "maybe"},
        {"source": "nowhere"},
        {"created_after": "soon"},
        {"q": "   "},
    ],
)
def test_a_filter_that_cannot_be_read_never_becomes_everyone(params):
    make("Ann", tags=["vip"])
    group = Group.objects.create(name="Broken", filter_params=params)
    with pytest.raises(UnknownFilter):
        group_contacts(group)


def test_the_group_screen_saves_the_filter(client, sign_in):
    sign_in("Manager")
    ann = make("Ann")
    make("Bo", tags=["vip"])
    data = {
        "name": "Best",
        "members": [ann.pk],
        "tag": "vip",
        "has_email": "false",
        "created_after": "2000-01-01",
        "q": "",
        "source": "",
        "has_phone": "",
        "created_before": "",
    }
    assert client.post(f"{GROUPS}add/", data).status_code == 302
    group = Group.objects.get()
    assert group.filter_params == {
        "tag": "vip",
        "has_email": "false",
        "created_after": "2000-01-01",
    }
    assert (
        client.get(f"{GROUPS}{group.pk}/change/").context["adminform"].form["tag"].value() == "vip"
    )
    assert ">2<" in client.get(GROUPS).content.decode().replace(" ", "").replace("\n", "")


def test_the_actions_tag_and_group_the_selected(client, sign_in):
    sign_in("Manager")
    ann, bo = make("Ann"), make("Bo")
    group = Group.objects.create(name="Best")
    chosen = {"_selected_action": [ann.pk]}
    client.post(CONTACTS, chosen | {"action": "add_tag", "tag": "vip", "group": ""})
    client.post(CONTACTS, chosen | {"action": "add_to_group", "tag": "", "group": group.pk})
    assert list(ann.tags.names()) == ["vip"]
    assert list(group.members.all()) == [ann]
    assert not bo.tags.exists()


def downloaded(response):
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"), newline="")))


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
def test_a_cell_a_spreadsheet_would_run_is_prefixed(start):
    assert safe_cell(f"{start}1+1") == f"'{start}1+1"


def test_a_plain_phone_number_is_left_alone():
    assert safe_cell("+19045550100") == "+19045550100"
    assert safe_cell("+19045550100, +19045550101") == "'+19045550100, +19045550101"
    assert safe_cell("Ann = Lee") == "Ann = Lee"


def test_the_export_prefixes_formulas(client, sign_in):
    manager = sign_in("Manager")
    contact = make(
        '=HYPERLINK("http://example.com")',
        "@SUM(A1)",
        phone="9045550100",
        email="-x@example.com",
        company="+1+1",
        notes="-2\nlines",
        tags=["=cmd"],
    )
    add_method(contact, "phone", "9045550101")
    response = client.post(EXPORT, {"format": "0"})
    [row] = downloaded(response)
    assert row["first_name"] == '\'=HYPERLINK("http://example.com")'
    assert row["last_name"] == "'@SUM(A1)"
    assert row["company"] == "'+1+1"
    assert row["notes"] == "'-2\nlines"
    assert row["tags"] == "'=cmd"
    assert row["email"] == "'-x@example.com"
    assert (row["phone"], row["other_phones"]) == ("+19045550100", "+19045550101")
    [event] = ActivityEvent.objects.filter(verb="contacts.exported")
    assert (event.actor, event.data) == (manager, {"count": 1})


def test_exporting_the_selected_exports_only_those(client, sign_in):
    sign_in("Admin")
    ann, _ = make("Ann"), make("Bo")
    chosen = {"action": "export_admin_action", "_selected_action": [ann.pk]}
    page = client.post(CONTACTS, chosen)
    assert page.status_code == 200
    rows = downloaded(client.post(EXPORT, {"format": "0", "export_items": [ann.pk]}))
    assert [row["first_name"] for row in rows] == ["Ann"]


def test_staff_view_contacts_and_cannot_import_change_or_export(client, sign_in):
    staff = sign_in("Staff")
    ann = make(phone="9045550100")
    assert not staff.has_perm("accounts.run_import")
    assert client.get(CONTACTS).status_code == 200
    assert "+19045550100" in client.get(f"{CONTACTS}{ann.pk}/change/").content.decode()
    assert client.get(f"{CONTACTS}add/").status_code == 403
    assert client.post(f"{CONTACTS}{ann.pk}/change/", form_data()).status_code == 403
    assert client.post(f"{CONTACTS}{ann.pk}/delete/", {"post": "yes"}).status_code == 403
    assert client.get(EXPORT).status_code == 403
    assert client.post(EXPORT, {"format": "0"}).status_code == 403
    action_form = client.get(CONTACTS).context["action_form"]  # None when there are no actions
    offered = dict(action_form.fields["action"].choices) if action_form else {}
    assert not {"export_admin_action", "add_tag", "add_to_group", "delete_selected"} & set(offered)
    for action in ("export_admin_action", "add_tag", "delete_selected"):
        response = client.post(
            CONTACTS,
            {
                "action": action,
                "_selected_action": [ann.pk],
                "tag": "x",
                "group": "",
                "post": "yes",
            },
        )
        assert response.status_code in (200, 302)
        assert "text/csv" not in response["Content-Type"]
    assert not ann.tags.exists()
    assert Contact.objects.filter(pk=ann.pk).exists()


@pytest.mark.parametrize("role", ["Manager", "Admin"])
def test_only_an_admin_deletes_a_contact(client, sign_in, role):
    sign_in(role)
    ann = make(phone="9045550100", tags=["vip"])
    response = client.post(f"{CONTACTS}{ann.pk}/delete/", {"post": "yes"})
    assert response.status_code == (302 if role == "Admin" else 403)
    assert Contact.objects.filter(pk=ann.pk).exists() is (role == "Manager")
    assert ContactMethod.objects.exists() is (role == "Manager")


def test_a_manager_adds_and_renames_tags(client, sign_in):
    sign_in("Manager")
    for name in ("Roofer", "Builder"):
        assert client.post("/admin/taggit/tag/add/", {"name": name}).status_code == 302
    ann = make(tags=["Roofer"])
    for tag in Tag.objects.order_by("pk"):
        response = client.post(f"/admin/taggit/tag/{tag.pk}/change/", {"name": f"{tag.name}s"})
        assert response.status_code == 302
    assert list(ann.tags.names()) == ["Roofers"]
