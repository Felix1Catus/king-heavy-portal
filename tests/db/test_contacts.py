"""A15: contacts, their phones and emails, search, groups and the export."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from taggit.models import Tag

from apps.consent.models import Suppression
from apps.contacts.admin import ContactAdmin
from apps.contacts.export import safe_cell
from apps.contacts.filters import UnknownFilter, group_contacts, search
from apps.contacts.models import Contact, ContactMethod, Group
from apps.contacts.services import add_method, delete_method, do_not_contact, merge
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
