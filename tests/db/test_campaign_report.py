"""D7 to D9: unsubscribing, replies, and what a campaign brought back."""

from datetime import timedelta
from decimal import Decimal

import pytest
import time_machine
from anymail.message import AnymailMessage
from django.urls import reverse

from apps.consent import services as consent
from apps.consent.models import Suppression
from apps.core.models import Channel, Secret, SiteSettings
from apps.leads.google_ads import TEST_FLAG
from apps.leads.models import Lead
from apps.messaging import campaigns, inbound, reply_address, reports
from apps.messaging.models import Campaign, InboundMessage, Message
from apps.messaging.providers import fake, postmark
from tests.db.test_campaigns import TEN_AM, campaign, confirm, person, phone, site

EMAIL = Channel.EMAIL
LEGAL = {"legal_name": "King Heavy Equipment LLC", "postal_address": "1 Example Rd, Jax FL"}


def mail_person(address, first=""):
    from apps.contacts.models import Contact
    from apps.contacts.services import add_method

    contact = Contact.objects.create(first_name=first)
    add_method(contact, "email", address)
    confirm(address, EMAIL)
    contact.tags.add("rented")
    return contact


def send(row, actor, run_jobs):
    campaigns.schedule(row, actor, approved=True)
    for _ in range(3):
        run_jobs()
        campaigns.pump_all()
    row.refresh_from_db()
    return row


@pytest.fixture
def clock():
    with time_machine.travel(TEN_AM, tick=True):
        yield


def later(**delta):
    return time_machine.travel(TEN_AM + timedelta(**delta), tick=True)


def test_the_report_counts_each_outcome(clock, make_user, run_jobs):
    owner = make_user("owner")
    site()
    ann = person(1, first="Ann")  # delivered, replies, rents
    person(2)  # refused
    person(5)  # not delivered
    bob = person(11, first="Bob")  # STOP
    person(12)  # delivered, silent
    person(13)  # delivered, a reply staff read as a no
    person(14, yes=False)  # in the set, left out
    old = Lead.objects.create(phone=phone(12))  # was already there before the offer
    row = send(campaign(), owner, run_jobs)
    assert row.status == "done"

    with later(hours=1):
        fake.reply(phone(1), "How much for a week?")
        fake.reply(phone(1), "Still there?")  # one person counts once
        fake.reply(phone(11), "STOP")
        refused = fake.reply(phone(13), "not interested")
        inbound.decide(refused, InboundMessage.Result.OPTED_OUT, owner)
        fake.reply(phone(14), "hello")  # never sent an offer
        lead = Lead.objects.create(phone=phone(1), status="converted", rental_amount=1200)
        Lead.objects.create(email="x@example.com", contact=ann)  # matched by contact
        Lead.objects.create(phone=phone(2))  # the offer never reached them
        Lead.objects.create(phone=phone(1), tracking={TEST_FLAG: True})

    got = reports.summary(row)
    wanted = {
        "in_set": 7,
        "left_out": 1,
        "waiting": 0,
        "sent": 5,
        "delivered": 4,
        "failed": 2,
        "replied": 1,
        "rate": 14,
        "rate_delivered": 25,
        "opted_out": 2,
        "leads": 2,
        "rentals": 1,
        "money": Decimal(1200),
        "no_amount": 0,
    }
    assert {k: got[k] for k in wanted} == wanted
    assert lead.pk
    assert old.pk
    assert bob.pk


def test_a_lead_counts_for_the_last_offer_only_and_not_for_ever(clock, make_user, run_jobs):
    owner = make_user("owner")
    site()
    person(1)
    first = send(campaign(name="First"), owner, run_jobs)
    with later(days=2):
        second = send(campaign(name="Second"), owner, run_jobs)
    with later(days=3):
        Lead.objects.create(phone=phone(1))
    with later(days=40):
        Lead.objects.create(phone=phone(1))
    rows, total = reports.overview([first, second])
    assert [r["leads"] for r in rows] == [0, 1]
    assert total["leads"] == 1
    assert reports.summary(first)["leads"] == 0


def test_the_report_page_the_export_and_the_money_page(clock, sign_in, run_jobs, client):
    owner = sign_in("owner")
    site()
    person(1, first="=Ann")
    row = send(campaign(), owner, run_jobs)
    with later(hours=1):
        fake.reply(phone(1), "=HYPERLINK(1)")
        Lead.objects.create(phone=phone(1), status="converted", rental_amount=900)
    page = client.get(reverse("admin:messaging_campaign_review", args=[row.pk]))
    assert "Results" in page.content.decode()
    assert "$900" in page.content.decode()
    export = client.get(reverse("admin:messaging_campaign_export", args=[row.pk]))
    text = export.content.decode("utf-8-sig")
    assert "'=Ann" in text
    assert "'=HYPERLINK(1)" in text
    assert ",900.00" in text
    money = client.get(reverse("admin:leads_spend_money"))
    assert money.context["offers_total"]["money"] == 900
    listing = client.get(
        reverse("admin:messaging_inboundmessage_changelist") + f"?campaign={row.pk}"
    )
    assert listing.context["cl"].result_count == 1


# Email


def email_campaign():
    return campaign(channel=EMAIL, subject="Spring", body="Ten percent off.")


def test_offer_email_goes_out_and_unsubscribed_people_are_skipped(clock, make_user, run_jobs):
    owner = make_user("owner")
    site(**LEGAL)
    for name in ("ann", "bob", "bounce", "cara"):
        mail_person(f"{name}@example.com")
    row = send(email_campaign(), owner, run_jobs)
    got = reports.summary(row)
    assert (got["sent"], got["delivered"], got["bounced"]) == (4, 3, 1)
    assert got["opted_out"] == 0  # a bounce is not a person asking to stop

    with later(hours=1):
        fake.reply("ann@example.com", "unsubscribe", channel="email")
        fake.reply("bob@example.com", "please call me", channel="email")
    got = reports.summary(row)
    assert (got["replied"], got["opted_out"]) == (1, 1)
    found = campaigns.evaluate(email_campaign())
    assert {r.address for r in found.receiving} == {"bob@example.com", "cara@example.com"}


def test_a_reply_to_our_own_address_is_tied_to_its_message(clock, make_user, run_jobs):
    owner = make_user("owner")
    site(email_reply_domain="reply.example.com", **LEGAL)
    ann = mail_person("ann@example.com")
    row = send(email_campaign(), owner, run_jobs)
    message = Message.objects.get(campaign=row)
    to = reply_address.make(message.pk, "reply.example.com")
    assert reply_address.read(to) == message.pk
    assert reply_address.read(to.replace(f"+{message.pk}.", f"+{message.pk + 1}.")) is None
    assert reply_address.make(message.pk, "") == ""

    got = fake.reply("ann.home@example.com", "unsubscribe", to=to, channel="email")
    assert got.reply_to == message
    assert got.contact == ann
    stopped = set(Suppression.objects.values_list("address", flat=True))
    assert stopped == {"ann@example.com", "ann.home@example.com"}


class Sent:
    message_id = "pm-1"


def test_postmark_gets_the_broadcast_stream_the_link_and_the_reply_address(db, monkeypatch):
    site(
        email_from_marketing="offers@example.com",
        email_from_alerts="alerts@example.com",
        email_reply_domain="reply.example.com",
        **LEGAL,
    )
    Secret.objects.create(name="postmark_server_token", ciphertext=b"x")
    monkeypatch.setattr(postmark.secrets, "get", lambda name: "token")
    made = []

    def keep(mail):
        made.append(mail)
        mail.anymail_status = Sent()

    monkeypatch.setattr(AnymailMessage, "send", keep)
    message = Message(
        pk=7, channel=EMAIL, category="marketing", to_address="a@example.com", body="Offer"
    )
    assert postmark.PostmarkEmail().send(message).provider_id == "pm-1"
    mail = made[0]
    assert mail.esp_extra == {"MessageStream": "broadcast"}
    assert mail.from_email == "offers@example.com"
    assert mail.body.endswith("Unsubscribe: {{{ pm:unsubscribe }}}")
    assert mail.reply_to == [reply_address.make(7, "reply.example.com")]

    message.category = "staff"
    postmark.PostmarkEmail().send(message)
    assert made[1].body == "Offer"
    assert made[1].esp_extra == {"MessageStream": "outbound"}
    assert not made[1].reply_to

    row = SiteSettings.load()
    row.email_from_marketing = ""
    row.save()
    message.category = "marketing"
    assert postmark.PostmarkEmail().send(message).code == "not_configured"


def test_a_lifted_unsubscribe_is_lifted_at_postmark_too(run_jobs, monkeypatch, settings):
    settings.PROVIDER_EMAIL = "live"
    monkeypatch.setattr(postmark.secrets, "get", lambda name: "token")
    posted = []

    class Answer:
        status_code = 200

        def raise_for_status(self):
            pass

    def post(url, **kwargs):
        posted.append((url, kwargs["json"]))
        return Answer()

    monkeypatch.setattr(postmark.requests, "post", post)
    row = consent.withdraw(
        EMAIL,
        "ann@example.com",
        Suppression.Reason.EMAIL_UNSUBSCRIBE,
        Suppression.Scope.MARKETING,
        consent.Source.EMAIL_LINK,
    )
    consent.lift(row, consent.Source.EMAIL_LINK)
    run_jobs()
    assert posted == [
        (
            "https://api.postmarkapp.com/message-streams/broadcast/suppressions/delete",
            {"Suppressions": [{"EmailAddress": "ann@example.com"}]},
        )
    ]
    assert Campaign.objects.count() == 0
