"""D11: the public sign-up page and staff's Record opt-in. Each sends one confirmation, and only
YES or the link makes the person eligible."""

import pytest
from django.urls import reverse

from apps.consent import services as consent
from apps.consent.models import ConsentEvent, ConsentState, ConsentText
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core.models import Channel, SiteSettings
from apps.messaging import campaigns
from apps.messaging.models import Campaign, FakeCall, InboundMessage, Message
from apps.messaging.providers import fake

PHONE, EMAIL = "+19045550101", "ann@example.com"


@pytest.fixture
def open_for_signup(db, make_user):
    row = SiteSettings.load()
    row.test_mode, row.marketing_sms_enabled, row.twilio_service_marketing = False, True, "MG-t"
    row.privacy_url = "https://example.com/privacy"
    row.save()
    admin = make_user("Admin", "publisher@example.com")
    for key in ("sms_marketing", "email_marketing"):
        consent.publish(ConsentText.objects.create(key=key, body=f"Yes, send me {key}."), admin)


def form(**more):
    return {
        "first_name": "Ann",
        "last_name": "Example",
        "phone": "(904) 555-0101",
        "email": EMAIL,
        "sms_box": "on",
        "email_box": "on",
        "sms_version": "1",
        "email_version": "1",
        **more,
    }


def confirmations():
    return Message.objects.filter(category="confirmation", system_key__endswith="confirm")


def test_the_page_shows_unticked_boxes_and_asks_for_nothing_it_cannot_confirm(client, db):
    assert "not open yet" in client.get("/offers").content.decode()


def test_sign_up_confirm_and_be_reached(client, open_for_signup, run_jobs):
    page = client.get("/offers")
    html = page.content.decode()
    assert "Yes, send me sms_marketing." in html
    assert "checked" not in html
    assert "script-src 'self'" in page["Content-Security-Policy"]

    assert "One more step" in client.post("/offers", form()).content.decode()
    client.post("/offers", form())  # a repeat sends nothing more
    run_jobs()
    assert sorted(confirmations().values_list("to_address", flat=True)) == [PHONE, EMAIL]
    assert not Contact.objects.exists()  # nobody is added by typing alone

    fake.reply(PHONE, "YES")
    run_jobs()
    link = FakeCall.objects.get(to=EMAIL).body.split("Confirm here: ")[1].strip()
    path = link[link.index("/c/") :]
    client.get(path)
    assert ConsentState.objects.get(address=EMAIL).status == "pending"
    client.post(path)

    contact = Contact.objects.get()
    assert (str(contact), contact.source) == ("Ann Example", "signup_page")
    assert sorted(contact.methods.values_list("value", flat=True)) == [PHONE, EMAIL]
    offer = Campaign(name="c", channel=Channel.SMS, body="Hi", audience={"everyone": True})
    assert [row.address for row in campaigns.evaluate(offer).receiving] == [PHONE]
    # Signing up is not a customer waiting for an answer, and nobody is emailed about it.
    assert not InboundMessage.objects.waiting().exists()
    assert not Message.objects.filter(category="staff").exists()


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"sms_box": "", "email_box": ""}, "Tick a box"),
        ({"phone": "12"}, "US mobile number"),
        ({"company_url": "x"}, "did not go through"),
    ],
)
def test_refused_forms_send_nothing(client, open_for_signup, change, said):
    data = {k: v for k, v in form(**change).items() if v or not k.endswith("_box")}
    assert said in client.post("/offers", data).content.decode()
    assert not ConsentEvent.objects.filter(action="requested").exists()


def test_the_page_is_limited_by_visitor(client, open_for_signup, settings):
    settings.CHAT_STARTS_PER_10_MIN = 1
    client.post("/offers", form())
    assert "a lot of tries" in client.post("/offers", form()).content.decode()


def test_staff_record_a_yes_and_the_customer_still_has_to_confirm(
    client, open_for_signup, sign_in, run_jobs
):
    staff = sign_in("Staff")
    contact = Contact.objects.create(first_name="Imported", source="towbook")
    add_method(contact, "phone", PHONE)
    url = reverse("admin:contacts_contact_opt_in", args=[contact.pk])
    assert "Yes, send me sms_marketing." in client.get(url).content.decode()
    data = {"addresses": [f"sms:{PHONE}"], "how": "counter", "said_yes": "on"}
    assert client.post(url, {**data, "said_yes": ""}).status_code == 200  # the box is required
    done = client.post(url, data, follow=True)
    assert "on its way" in done.content.decode()
    again = client.post(url, data, follow=True)
    assert "no second one" in again.content.decode()
    run_jobs()
    assert confirmations().count() == 1
    assert ConsentState.objects.get().status == "pending"
    event = ConsentEvent.objects.filter(action="requested").first()
    assert (event.source, event.actor, event.evidence["how"]) == ("staff", staff, "counter")
    fake.reply(PHONE, "yes")
    assert ConsentState.objects.get().status == "confirmed"
    assert Contact.objects.count() == 1
