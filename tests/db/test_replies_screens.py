"""The replies screens, the lead's Do not contact and the chat's offers boxes."""

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.chat import service
from apps.consent.models import ConsentText, Suppression
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core.models import SiteSettings
from apps.leads.models import Lead
from apps.messaging.models import InboundMessage
from apps.messaging.providers import fake

PHONE = "+19045550112"


@pytest.fixture
def reply(db):
    contact = Contact.objects.create(first_name="Cy")
    add_method(contact, "phone", PHONE)
    return fake.reply(PHONE, "Do you deliver? no more emails")


def test_the_list_the_page_and_the_banner(reply, client, sign_in):
    sign_in("Staff")
    page = client.get(reverse("admin:messaging_inboundmessage_changelist"))
    assert b"Do you deliver?" in page.content
    assert b"Decide if it is a no" in page.content
    home = client.get("/admin/").context["home"]["start"]
    assert home["title"] == "1 reply is waiting for an answer"
    one = client.get(reverse("admin:messaging_inboundmessage_change", args=[reply.pk]))
    assert b"Make a lead" in one.content
    assert (
        b"Do you deliver?"
        in client.get(reverse("admin:contacts_contact_change", args=[reply.contact_id])).content
    )


def test_make_a_lead_from_a_reply_once(reply, client, sign_in):
    sign_in("Staff")
    do = reverse("admin:messaging_inboundmessage_do", args=[reply.pk])
    client.post(do, {"do": "lead"})
    client.post(do, {"do": "lead"})
    lead = Lead.objects.get()
    assert (lead.phone, lead.contact_id, lead.name) == (PHONE, reply.contact_id, "Cy")
    assert "Do you deliver?" in lead.job_notes
    assert not InboundMessage.objects.waiting().exists()
    page = client.get(reverse("admin:leads_lead_change", args=[lead.pk]))
    assert b"Replies from them" in page.content


def test_stop_messaging_from_the_page_and_the_list(reply, client, sign_in):
    sign_in("Staff")
    other = fake.reply("+19045550113", "hello")
    client.post(reverse("admin:messaging_inboundmessage_do", args=[reply.pk]), {"do": "opted_out"})
    client.post(
        reverse("admin:messaging_inboundmessage_changelist"),
        {"action": "stop_messaging", "_selected_action": [other.pk]},
    )
    assert set(Suppression.objects.active().values_list("address", flat=True)) == {
        PHONE,
        "+19045550113",
    }


def test_do_not_contact_from_a_lead_without_a_contact(client, sign_in, db):
    lead = Lead.objects.create(phone=PHONE, email="cy@example.com")
    sign_in("Staff")
    address = reverse("admin:leads_lead_do_not_contact", args=[lead.pk])
    assert client.get(address).status_code == 200
    assert not Suppression.objects.exists()  # looking changes nothing
    client.post(address)
    assert set(Suppression.objects.values_list("channel", "reason")) == {
        ("sms", "do_not_contact"),
        ("email", "do_not_contact"),
    }


def test_the_chat_shows_offers_boxes_only_when_they_can_be_confirmed(db, settings):
    for key in ConsentText.Key.values:
        ConsentText.objects.create(key=key, body=f"Words for {key}", published_at=timezone.now())
    SiteSettings.load()

    def shown():
        return [box.key for box in service.catalog().consent.boxes]

    assert shown() == ["sms_quote", "email_marketing"]
    SiteSettings.objects.update(marketing_sms_enabled=True, twilio_service_marketing="MG-test")
    assert shown() == ["sms_quote", "sms_marketing", "email_marketing"]
    settings.PROVIDER_EMAIL = "live"  # no key or sender saved
    assert shown() == ["sms_quote", "sms_marketing"]
