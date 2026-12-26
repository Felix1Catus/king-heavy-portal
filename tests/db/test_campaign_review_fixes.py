"""Defects found by the review of the campaigns stage."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from apps.consent import services as consent
from apps.consent.models import ConsentState, ConsentText, Suppression
from apps.contacts.filters import filtered
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core.models import Channel, SiteSettings
from apps.messaging import campaigns, events, inbound, reply_address, reports
from apps.messaging.handlers import InboundEvent
from apps.messaging.models import Campaign, InboundMessage, Message, ProviderEvent, Recipient
from apps.messaging.providers import fake
from tests.db.test_campaigns import TEN_AM, campaign, confirm, person, phone, site

PHONE, EMAIL = "+19045550101", "ann@example.com"


@pytest.fixture
def signup_open(db, make_user):
    site(privacy_url="https://example.com/privacy")
    admin = make_user("Admin", "publisher@example.com")
    for key in ("sms_marketing", "email_marketing"):
        consent.publish(ConsentText.objects.create(key=key, body=f"Words for {key}."), admin)


@pytest.fixture
def clock():
    with time_machine.travel(TEN_AM, tick=True):
        yield


def at(**delta):
    return time_machine.travel(TEN_AM + timedelta(**delta), tick=True)


def send(row, actor, run_jobs):
    campaigns.schedule(row, actor, approved=True)
    for _ in range(3):
        run_jobs()
        campaigns.pump_all()
    row.refresh_from_db()
    return row


def signup(client, **more):
    data = {"first_name": "Vic", "email": EMAIL, "email_box": "on", "email_version": "1", **more}
    return client.post("/offers", data)


def why(row):
    return {found.address: found.why for found in campaigns.evaluate(row).rows}


# Sign-up and confirmation


def test_a_later_sign_up_cannot_name_the_person(client, signup_open, run_jobs):
    signup(client)
    run_jobs()
    signup(client, first_name="PAY AT evil.example")
    assert consent.confirm(Channel.EMAIL, EMAIL, consent.Source.EMAIL_LINK)
    assert Contact.objects.get().first_name == "Vic"


def test_yes_counts_only_once_the_confirmation_has_left(signup_open, run_jobs):
    SiteSettings.objects.update(sending_paused=True)
    wording = ("sms_marketing", 1)
    consent.request("sms", PHONE, "marketing", "signup_page", wording, True)
    run_jobs()
    assert Message.objects.get(category="confirmation").status == "queued"
    fake.reply(PHONE, "yes")
    assert ConsentState.objects.get(address=PHONE).status == "pending"


@pytest.mark.parametrize("field", ["first_name", "email_version", "phone", "email"])
def test_a_nul_in_the_sign_up_form_is_no_error(client, signup_open, field):
    assert signup(client, **{field: "1\x00"}).status_code == 200


def test_a_nul_in_a_reply_is_still_recorded(clean_queue):
    text = InboundEvent("twilio", "SM\x001", "sms", PHONE, body="ST\x00OP")
    events.take(text, b"one")
    assert InboundMessage.objects.get().keyword == "stop"
    assert Suppression.objects.active("sms", PHONE).exists()


# Who is left out


def test_words_that_sound_like_no_hold_offers_until_staff_decide(db, make_user):
    site()
    ann = person(1)
    add_method(ann, "phone", phone(2))
    confirm(phone(2))
    row = campaign()
    said = fake.reply(phone(1), "Please stop texting me")
    assert why(row) == {phone(1): "maybe_no"}
    staff = make_user("Staff")
    inbound.decide(said, InboundMessage.Result.DONE, staff)  # dealt with is not "not a no"
    assert why(row) == {phone(1): "maybe_no"}
    inbound.decide(said, InboundMessage.Result.KEPT, staff)
    inbound.decide(said, InboundMessage.Result.DONE, staff)
    assert why(row) == {phone(1): ""}


def test_a_stop_holds_offers_to_their_other_number_too(db):
    site()
    ann = person(1)
    add_method(ann, "phone", phone(2))
    confirm(phone(2))
    row = campaign()
    fake.reply(phone(1), "STOP")
    assert [r.why for r in campaigns.evaluate(row).rows] == ["opted_out"]
    fake.reply(phone(1), "START")
    assert why(row) == {phone(2): ""}  # the STOP is over; number 1 must confirm again


def test_a_stop_after_the_start_of_a_campaign_reaches_the_other_number(clock, make_user, run_jobs):
    site(sending_paused=False)
    ann = person(1)
    add_method(ann, "phone", phone(2))
    confirm(phone(2))
    fake.reply(phone(1), "STOP")
    waiting = Message(
        channel="sms",
        category="marketing",
        to_address=phone(2),
        contact=ann,
        body="Sale. Reply STOP to opt out.",
    )
    from apps.messaging import gate

    assert gate.check(waiting, SiteSettings.load(), timezone.now()) == gate.Block(
        "stopped_elsewhere"
    )


# Replies found again, and what they are credited to


def test_a_retried_start_does_not_lift_a_later_stop(clean_queue, monkeypatch):
    real = inbound.on_inbound
    with at(minutes=0):
        fake.reply(PHONE, "STOP")

    def broken(event):
        raise RuntimeError

    with at(minutes=1):
        monkeypatch.setattr(inbound, "on_inbound", broken)
        events.take(InboundEvent("twilio", "SM1", "sms", PHONE, body="START"), b"start")
        monkeypatch.setattr(inbound, "on_inbound", real)
    with at(minutes=2):
        events.take(InboundEvent("twilio", "SM2", "sms", PHONE, body="STOP"), b"stop")
    with at(minutes=10):
        events.process(ProviderEvent.objects.get(processed_at=None).pk)
    assert Suppression.objects.active("sms", PHONE).exists()


def two_offers(owner, run_jobs, second_status=None):
    person(1)
    first = send(campaign(name="A"), owner, run_jobs)
    with at(days=2):
        second = send(campaign(name="B"), owner, run_jobs)
    if second_status:
        Message.objects.filter(campaign=second).update(status=second_status)
    return first, second


@pytest.mark.parametrize("status", ["failed", "bounced", "blocked"])
def test_a_reply_is_not_credited_to_an_offer_that_never_came(clock, make_user, run_jobs, status):
    site()
    first, second = two_offers(make_user("owner"), run_jobs, status)
    with at(days=3):
        said = fake.reply(phone(1), "How much?")
    assert said.reply_to.campaign == first


def test_a_reply_found_late_is_credited_to_the_offer_before_it(clock, make_user, run_jobs):
    site()
    first, second = two_offers(make_user("owner"), run_jobs)
    written = TEN_AM + timedelta(days=1)
    with at(days=3):
        said = inbound.on_inbound(
            InboundEvent("fake", "late", "sms", phone(1), body="Yo", received_at=written)
        )
    assert said.reply_to.campaign == first


# The figures


def test_text_cost_counts_only_what_went(clock, make_user):
    site()
    owner = make_user("owner")
    person(1)
    row = campaigns.schedule(campaign(), owner, approved=True)
    campaigns.start(row.pk)
    campaigns.cancel(row, owner)
    row.refresh_from_db()
    assert reports.summary(row)["cost"] == Decimal("0.00")


def test_the_total_counts_a_person_who_opted_out_once(clock, make_user, run_jobs):
    site()
    first, second = two_offers(make_user("owner"), run_jobs)
    with at(days=3):
        fake.reply(phone(1), "STOP")
    rows, total = reports.overview([first, second])
    assert [r["opted_out"] for r in rows] == [1, 1]
    assert total["opted_out"] == 1
    assert Recipient.objects.filter(opted_out_at=None).count() == 0


def test_the_date_boxes_use_eastern_days(db):
    SiteSettings.load()
    contact = Contact.objects.create(first_name="Late")
    nine_pm_jan_5 = datetime(2027, 1, 6, 2, 0, tzinfo=UTC)
    Contact.objects.filter(pk=contact.pk).update(created_at=nine_pm_jan_5)
    everyone = Contact.objects.all()
    assert list(filtered({"created_before": "2027-01-05"}, everyone)) == [contact]
    assert list(filtered({"created_after": "2027-01-06"}, everyone)) == []
    assert list(filtered({"created_after": "2027-01-05"}, everyone)) == [contact]
    assert list(filtered({"created_before": "9999-12-31"}, everyone)) == [contact]


# What staff are told


def test_record_opt_in_says_when_test_mode_will_hold_it_back(client, signup_open, sign_in):
    SiteSettings.objects.update(test_mode=True)
    contact = Contact.objects.create(first_name="Ann")
    add_method(contact, "phone", PHONE)
    sign_in("owner")
    page = client.post(
        reverse("admin:contacts_contact_opt_in", args=[contact.pk]),
        {"addresses": [f"sms:{PHONE}"], "how": "counter", "said_yes": "on"},
        follow=True,
    )
    said = " ".join(str(m) for m in page.context["messages"])
    assert "not on the test list" in said
    assert "nothing will be sent" in said


def test_record_opt_in_names_what_is_missing(client, sign_in):
    contact = Contact.objects.create(first_name="Ann")
    sign_in("owner")
    url = reverse("admin:contacts_contact_opt_in", args=[contact.pk])
    html = client.get(url).content.decode()
    assert "messaging service" in html
    assert "publish" in html.lower()


def test_the_contact_list_says_who_said_yes(client, sign_in):
    person(1, first="Ann")
    person(2, first="Bob", yes=False)
    sign_in("owner")
    html = client.get(reverse("admin:contacts_contact_changelist")).content.decode()
    assert "Said yes" in html
    assert "Not yet" in html
    assert "May contact" not in html


def test_outside_hours_the_page_says_when_it_goes(client, sign_in, run_jobs):
    site()
    owner = sign_in("owner")
    person(1)
    with time_machine.travel(datetime(2027, 1, 5, 9, 53, tzinfo=UTC), tick=False):  # 4:53 AM
        row = campaign()
        review = reverse("admin:messaging_campaign_review", args=[row.pk])
        assert "from about Jan 5, 2027 at " in client.get(review).content.decode()
        send(row, owner, run_jobs)
        html = client.get(review).content.decode()
    assert "Waiting for sending hours" in html
    assert "Jan 5, 2027 at " in html


def test_an_admin_can_publish_wording_from_its_own_page(client, sign_in):
    sign_in("Admin")
    wording = ConsentText.objects.create(key="sms_marketing", body="Words.")
    url = reverse("admin:consent_consenttext_change", args=[wording.pk])
    assert "Publish this wording" in client.get(url).content.decode()
    client.post(reverse("admin:consent_consenttext_publish", args=[wording.pk]))
    wording.refresh_from_db()
    assert wording.published_at


# Second look


@pytest.mark.parametrize(
    "words",
    [
        "Quit texting me",
        "Please take me off your list",
        "opt me out",
        "Cancel these texts please",
        "lose my number",
    ],
)
def test_other_ways_of_saying_no_hold_offers(clock, db, words):
    site()
    person(1)
    fake.reply(phone(1), words)
    assert why(campaign())[phone(1)] == "maybe_no"


def test_asking_about_a_booking_is_not_a_no(clock, db):
    site()
    person(1)
    fake.reply(phone(1), "Can I cancel my booking for Friday and take Monday?")
    assert why(campaign())[phone(1)] == ""


def test_stop_messaging_from_another_mailbox_stops_the_one_we_wrote_to(
    clock, run_jobs, make_user, settings
):
    settings.MARKETING_EMAIL_ENABLED = True
    site(
        legal_name="Example Rentals",
        postal_address="1 Example Road",
        email_reply_domain="in.example.com",
    )
    admin = make_user("Admin")
    ann = Contact.objects.create(first_name="Ann")
    add_method(ann, "email", EMAIL)
    confirm(EMAIL, "email")
    ann.tags.add("rented")
    send(campaign(channel="email", subject="Sale", body="Sale on"), admin, run_jobs)
    offer = Message.objects.get(category="marketing")
    reply = fake.reply(
        "ann@home.example.com",
        "Please no more of these.",
        channel="email",
        to=reply_address.make(offer.pk, "in.example.com"),
    )
    inbound.decide(reply, InboundMessage.Result.OPTED_OUT, admin)
    assert why(campaign(name="two", channel="email", subject="Two", body="Two"))[EMAIL]


def test_a_yes_written_before_the_confirmation_left_does_not_count(signup_open, run_jobs):
    before = timezone.now() - timedelta(minutes=1)
    consent.request("sms", PHONE, "marketing", "signup_page", ("sms_marketing", 1), True)
    run_jobs()
    assert Message.objects.get(category="confirmation").status != "queued"
    late = InboundEvent("twilio", "SM-late", "sms", PHONE, body="yes", received_at=before)
    inbound.on_inbound(late)
    assert ConsentState.objects.get(address=PHONE).status == "pending"
    fake.reply(PHONE, "yes")
    assert ConsentState.objects.get(address=PHONE).status == "confirmed"


def test_a_resumed_campaign_stays_in_the_period_it_sent_in(clock, make_user, run_jobs):
    owner = make_user("Admin")
    site()
    person(1)
    row = send(campaign(), owner, run_jobs)
    Campaign.objects.filter(pk=row.pk).update(started_at=TEN_AM - timedelta(days=40))
    assert list(reports.started(TEN_AM - timedelta(days=30))) == [row]
