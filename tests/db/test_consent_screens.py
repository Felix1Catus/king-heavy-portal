"""A16: the screens for wording, history, opt-outs and Do not contact."""

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.consent import services
from apps.consent.models import ConsentEvent, ConsentState, ConsentText, Suppression
from apps.contacts.models import Contact, ContactMethod
from apps.contacts.services import add_method, do_not_contact

from .test_contacts import form_data

PHONE = "+19045550100"
EMAIL = "ann@example.com"
OPT_OUTS = "admin:consent_suppression_changelist"


def url(name, *args):
    return reverse(name, args=args)


def ann(**addresses):
    contact = Contact.objects.create(first_name="Ann", last_name="Lee")
    for kind, value in addresses.items():
        add_method(contact, kind, value)
    return contact


def opted_out():
    return sorted(Suppression.objects.active().values_list("channel", "address", "reason"))


def said(response):
    return " ".join(str(message) for message in response.context["messages"])


def publish(client, *wordings):
    return client.post(
        url("admin:consent_consenttext_changelist"),
        {"action": "publish_selected", "_selected_action": [w.pk for w in wordings]},
        follow=True,
    )


def test_an_admin_writes_and_publishes_wording(client, sign_in):
    admin = sign_in("Admin")
    add = url("admin:consent_consenttext_add")
    client.post(add, {"key": "sms_quote", "body": "Text me about my quote."})
    wording = ConsentText.objects.get()
    assert (wording.version, wording.published_at) == (1, None)
    change = url("admin:consent_consenttext_change", wording.pk)
    client.post(change, {"body": "You may text me about my quote."})
    assert "Published Texts about a quote, version 1" in said(publish(client, wording))
    wording.refresh_from_db()
    assert (wording.body, wording.published_by) == ("You may text me about my quote.", admin)
    # Published: it can be read, and no longer changed or deleted.
    assert client.get(change).status_code == 200
    assert client.post(change, {"body": "Something else"}).status_code == 403
    assert client.post(url("admin:consent_consenttext_delete", wording.pk)).status_code == 403
    assert "already published" in said(publish(client, wording))
    wording.refresh_from_db()
    assert wording.body == "You may text me about my quote."


def test_a_manager_reads_wording_and_cannot_publish_it(client, sign_in):
    wording = ConsentText.objects.create(key="sms_quote", body="Words")
    sign_in("Manager")
    assert client.get(url("admin:consent_consenttext_changelist")).status_code == 200
    publish(client, wording)
    wording.refresh_from_db()
    assert wording.published_at is None


def test_an_admin_adds_an_opt_out_heard_on_the_phone(client, sign_in):
    admin = sign_in("Admin")
    add = url("admin:consent_suppression_add")
    posted = {"channel": "sms", "address": "(904) 555-0100", "detail": "Rang to say stop"}
    assert client.post(add, posted).status_code == 302
    row = Suppression.objects.get()
    assert (row.address, row.reason, row.scope) == (PHONE, "manual", "all")
    assert (row.detail, row.created_by) == ("Rang to say stop", admin)
    withdrawn = ConsentState.objects.filter(status="withdrawn")
    assert sorted(state.purpose for state in withdrawn) == ["marketing", "quote"]
    client.post(add, posted)  # the same again: one opt-out still stands
    assert Suppression.objects.count() == 1
    wrong = client.post(add, {"channel": "email", "address": "not an address", "detail": ""})
    assert wrong.status_code == 200
    assert "Enter an email address." in wrong.content.decode()
    assert Suppression.objects.count() == 1


def test_an_opt_out_cannot_be_edited_or_deleted_from_the_screens(client, sign_in):
    row = services.withdraw("sms", PHONE, "manual", "all", "staff")
    sign_in("owner")
    change = url("admin:consent_suppression_change", row.pk)
    assert client.post(change, {"channel": "sms", "address": "+19045550199"}).status_code == 403
    assert client.post(url("admin:consent_suppression_delete", row.pk)).status_code == 403
    client.post(url(OPT_OUTS), {"action": "delete_selected", "_selected_action": [row.pk]})
    row.refresh_from_db()
    assert row.address == PHONE


def test_an_admin_lifts_an_opt_out_with_a_reason(client, sign_in):
    row = services.withdraw("email", EMAIL, "hard_bounce", "all", "staff")
    admin = sign_in("Admin")
    change = client.get(url("admin:consent_suppression_change", row.pk))
    lift = url("admin:consent_suppression_lift", row.pk)
    assert lift in change.content.decode()
    assert client.post(lift, {"note": "   "}).status_code == 200
    assert Suppression.objects.active().exists()
    assert client.post(lift, {"note": "Mailbox fixed"}).status_code == 302
    row.refresh_from_db()
    assert (row.lifted_by, row.lift_reason) == (admin, "Mailbox fixed")
    assert ConsentState.objects.get().status == "withdrawn"


@pytest.mark.parametrize(
    ("channel", "address", "reason"),
    [("sms", PHONE, "sms_stop"), ("email", EMAIL, "complaint")],
)
def test_a_stop_or_a_complaint_has_no_lift_on_screen(client, sign_in, channel, address, reason):
    row = services.withdraw(channel, address, reason, "all", "staff")
    sign_in("owner")
    lift = url("admin:consent_suppression_lift", row.pk)
    assert lift not in client.get(url("admin:consent_suppression_change", row.pk)).content.decode()
    refused = client.post(lift, {"note": "please"})
    assert refused.status_code == 200
    assert "cannot be lifted this way" in refused.content.decode()
    assert Suppression.objects.active().exists()


def test_staff_mark_do_not_contact_after_a_confirmation_page(client, sign_in):
    contact = ann(phone=PHONE, email=EMAIL)
    staff = sign_in("Staff")
    button = f"{url('admin:contacts_contact_do_not_contact')}?id={contact.pk}"
    shown = client.get(url("admin:contacts_contact_change", contact.pk)).content.decode()
    assert button in shown
    page = client.get(button)
    assert "(904) 555-0100" in page.content.decode() or PHONE in page.content.decode()
    assert not Suppression.objects.exists()  # looking changes nothing
    assert client.post(button).status_code == 302
    contact.refresh_from_db()
    assert contact.do_not_contact_by == staff
    assert opted_out() == [
        ("email", EMAIL, "do_not_contact"),
        ("sms", PHONE, "do_not_contact"),
    ]
    after = client.get(url("admin:contacts_contact_change", contact.pk)).content.decode()
    assert button not in after
    assert url("admin:contacts_contact_allow", contact.pk) not in after  # Admins only


def test_do_not_contact_for_several_from_the_list(client, sign_in):
    first = ann(phone=PHONE)
    second = Contact.objects.create(first_name="Bo")
    add_method(second, "email", "bo@example.com")
    sign_in("Staff")
    listed = url("admin:contacts_contact_changelist")
    chosen = {"action": "do_not_contact_selected", "_selected_action": [first.pk, second.pk]}
    asked = client.post(listed, chosen)
    assert asked.status_code == 200
    assert not Suppression.objects.exists()
    confirm = url("admin:contacts_contact_do_not_contact")
    assert f'action="{confirm}"' in asked.content.decode()
    assert client.post(confirm, {"ids": asked.context["ids"]}).status_code == 302
    assert len(opted_out()) == 2
    assert Contact.objects.filter(do_not_contact_at__isnull=False).count() == 2


def test_do_not_contact_for_every_contact_on_a_long_list(client, sign_in):
    """1,100 ids fit in no address, and are more fields than Django takes in one form."""
    first = ann(phone=PHONE)
    Contact.objects.bulk_create(Contact(first_name=f"P{n}") for n in range(1100))
    sign_in("Manager")
    everyone = {
        "action": "do_not_contact_selected",
        "_selected_action": [first.pk],
        "select_across": "1",  # "Select all 1101 contacts"
    }
    asked = client.post(url("admin:contacts_contact_changelist"), everyone)
    assert asked.status_code == 200  # not sent on to an address listing everybody
    confirm = url("admin:contacts_contact_do_not_contact")
    assert client.post(confirm, {"ids": asked.context["ids"]}).status_code == 302
    assert not Contact.objects.filter(do_not_contact_at=None).exists()


def test_only_an_admin_lifts_do_not_contact(client, sign_in, make_user):
    contact = ann(phone=PHONE)
    do_not_contact(contact, make_user("Staff"))
    allow = url("admin:contacts_contact_allow", contact.pk)
    sign_in("Manager")
    assert client.post(allow, {"note": "please"}).status_code == 403
    client.logout()
    sign_in("Admin")
    assert allow in client.get(url("admin:contacts_contact_change", contact.pk)).content.decode()
    assert client.post(allow, {"note": ""}).status_code == 200
    assert Suppression.objects.active().exists()
    assert client.post(allow, {"note": "Marked by mistake"}).status_code == 302
    contact.refresh_from_db()
    assert contact.do_not_contact_at is None
    assert not Suppression.objects.active().exists()


def test_a_number_typed_on_a_do_not_contact_contact_is_opted_out(client, sign_in, make_user):
    contact = ann(phone=PHONE)
    do_not_contact(contact, make_user("Staff"))
    sign_in("Manager")
    change = url("admin:contacts_contact_change", contact.pk)
    method = contact.methods.get()
    posted = form_data(("email", EMAIL), initial=[method])
    posted["methods-0-value"] = "904 555 0101"  # the old number is corrected too
    assert client.post(change, posted).status_code == 302
    assert opted_out() == [
        ("email", EMAIL, "do_not_contact"),
        ("sms", PHONE, "do_not_contact"),
        ("sms", "+19045550101", "do_not_contact"),
    ]


def test_deleting_a_contact_in_the_admin_keeps_history_and_opt_outs(client, sign_in):
    contact = ann(phone=PHONE, email=EMAIL)
    admin = sign_in("Admin")
    do_not_contact(contact, admin)
    history = ConsentEvent.objects.count()
    delete = url("admin:contacts_contact_delete", contact.pk)
    assert client.get(delete).status_code == 200
    assert client.post(delete, {"post": "yes"}).status_code == 302
    assert not Contact.objects.exists()
    assert not ContactMethod.objects.exists()
    assert ConsentEvent.objects.count() == history
    assert len(opted_out()) == 2


def test_the_contact_page_shows_history_and_opt_outs_escaped(client, sign_in):
    contact = ann(phone=PHONE)
    ConsentText.objects.create(key="sms_quote", body="Words", published_at=timezone.now())
    services.request("sms", PHONE, "quote", "chat", ("sms_quote", 1), True)
    services.withdraw("sms", PHONE, "sms_stop", "all", "sms_reply")
    # An address that could not be read is kept as it came, so it must be escaped when shown.
    services.withdraw("sms", "<img src=x>", "manual", "all", "staff", contact=contact)
    sign_in("Staff")
    page = client.get(url("admin:contacts_contact_change", contact.pk)).content.decode()
    for shown in ("Consent history", "Texted STOP", "In force", "Website chat", "v1", "ticked"):
        assert shown in page
    assert "&lt;img src=x&gt;" in page
    assert "<img src=x>" not in page


def test_the_history_list_is_searchable_and_read_only(client, sign_in):
    services.withdraw("sms", PHONE, "sms_stop", "all", "sms_reply")
    sign_in("owner")
    listed = client.get(url("admin:consent_consentevent_changelist"), {"q": "5550100"})
    assert listed.context["cl"].result_count == 2
    one = ConsentEvent.objects.first()
    assert client.get(url("admin:consent_consentevent_add")).status_code == 403
    change = url("admin:consent_consentevent_change", one.pk)
    assert client.get(change).status_code == 200
    assert client.post(change, {"address": "+19045550199"}).status_code == 403
