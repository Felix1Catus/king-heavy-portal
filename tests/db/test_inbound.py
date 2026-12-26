"""STOP, replies, staff decisions and offers confirmation (B16, D1), through the fake provider."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from apps.consent import confirmations
from apps.consent import services as consent
from apps.consent.models import ConsentEvent, ConsentState, ConsentText, Suppression
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core.models import SiteSettings, TestAddress
from apps.leads.models import Lead
from apps.messaging import inbound, send
from apps.messaging.models import InboundMessage, Message
from apps.messaging.providers import fake

PHONE = "+19045550111"
EMAIL = "bo@example.com"


@pytest.fixture
def ready(clean_queue):
    """Offers are set up, test mode off, wording published."""
    for key in ConsentText.Key.values:
        ConsentText.objects.create(key=key, body=f"Words for {key}", published_at=timezone.now())
    SiteSettings.load()
    SiteSettings.objects.update(
        test_mode=False,
        marketing_sms_enabled=True,
        twilio_service_marketing="MG-test",
        sms_from_marketing="+19045550190",
    )


def state(channel, address):
    row = ConsentState.objects.filter(channel=channel, address=address, purpose="marketing")
    return row.values_list("status", flat=True).first()


def sent(**filters):
    return list(Message.objects.filter(**filters).order_by("pk"))


def stopped(address=PHONE):
    return sorted(Suppression.objects.active().filter(address=address).values_list("reason"))


@pytest.mark.parametrize(
    "words", ["STOP", "stop.", "Stop all", "UNSUBSCRIBE", "end", "quit", "OptOut", "opt out!"]
)
def test_every_way_of_saying_stop_stops(words, ready):
    row = fake.reply(PHONE, words)
    assert row.keyword == "stop"
    assert stopped() == [("sms_stop",)]
    assert not InboundMessage.objects.answers().exists()  # a STOP is not a success


def test_twilios_own_stop_flag_counts_whatever_the_words(ready):
    from apps.messaging.handlers import InboundEvent

    inbound.on_inbound(InboundEvent("fake", "a", "sms", PHONE, body="arret", opt_out_type="STOP"))
    assert stopped() == [("sms_stop",)]
    assert sent() == []  # Twilio answered it


def test_opt_out_gets_one_answer_and_the_next_text_is_blocked(ready, run_jobs):
    fake.reply(PHONE, "OPT OUT")
    fake.reply(PHONE, "opt out")
    run_jobs()
    (ack,) = sent(system_key="stop_ack")
    assert (ack.status, ack.to_address) == ("delivered", PHONE)
    later = send.queue("sms", "marketing", PHONE, "x", "Offer")
    run_jobs()
    later.refresh_from_db()
    assert (later.status, later.reason) == ("blocked", "opted_out")


def test_stop_itself_gets_no_answer_from_us(ready, run_jobs):
    fake.reply(PHONE, "STOP")
    run_jobs()
    assert sent(category="confirmation") == []


def test_a_stop_blocks_what_is_already_waiting(ready):
    waiting = send.queue("sms", "marketing", PHONE, "w", "Offer")
    fake.reply(PHONE, "stop")
    waiting.refresh_from_db()
    assert (waiting.status, waiting.reason) == ("blocked", "opted_out")


def test_start_lifts_a_stop_and_yes_never_does(ready):
    fake.reply(PHONE, "STOP")
    fake.reply(PHONE, "Yes")
    assert stopped() == [("sms_stop",)]
    fake.reply(PHONE, "Unstop")
    assert stopped() == []


def test_the_same_message_twice_is_taken_once(ready):
    assert fake.reply(PHONE, "Call me", provider_id="one") is not None
    assert fake.reply(PHONE, "Call me", provider_id="one") is None
    assert InboundMessage.objects.count() == 1


def test_a_reply_is_stored_on_the_contact_and_lead_and_staff_are_told(
    ready, run_jobs, make_user, mailoutbox
):
    make_user("Staff", "crew@example.com")
    contact = Contact.objects.create(first_name="Bo")
    add_method(contact, "phone", PHONE)
    offer = send.queue("sms", "staff", PHONE, "o", "Offer")
    Message.objects.filter(pk=offer.pk).update(
        category="marketing", status="sent", claimed_at=timezone.now()
    )
    row = fake.reply("(904) 555-0111", "Is the 317G free Friday?")
    assert (row.contact, row.keyword, row.reply_to_id) == (contact, "", offer.pk)
    assert list(inbound.replies_for(contact=contact)) == [row]
    lead = Lead.objects.create(phone=PHONE)
    assert list(inbound.replies_for([("sms", lead.phone)])) == [row]
    run_jobs()
    (notice,) = sent(category="staff", channel="email")
    assert notice.to_address == "crew@example.com"
    assert "Is the 317G free Friday?" in notice.body
    assert str(row.pk) in notice.body


def test_words_that_sound_like_no_wait_for_a_person(ready, make_user):
    row = fake.reply(PHONE, "Please remove me, wrong number")
    today = row.received_at.astimezone(ZoneInfo("America/New_York")).date()
    assert stopped() == []
    assert row.review_due > today + timedelta(days=10)  # business days skip weekends
    assert inbound._business_days_from(date(2026, 12, 25), 10) == date(2027, 1, 8)
    admin = make_user("Admin")
    inbound.decide(row, "opted_out", admin)
    assert stopped() == [("manual",)]
    assert not InboundMessage.objects.answers().exists()
    inbound.decide(row, "done", admin)  # an opt-out is not undone from here
    assert InboundMessage.objects.get().review_result == "opted_out"


def test_a_start_found_late_does_not_undo_a_later_stop(ready):
    from apps.messaging.handlers import InboundEvent

    fake.reply(PHONE, "STOP")
    earlier = timezone.now() - timedelta(hours=1)
    inbound.on_inbound(InboundEvent("fake", "old", "sms", PHONE, body="start", received_at=earlier))
    assert stopped() == [("sms_stop",)]


@pytest.mark.parametrize(
    ("subject", "body", "keyword"),
    [
        ("Re: offers", "unsubscribe", "stop"),
        ("Re: offers", "Please remove me from this list\nthanks", "stop"),
        ("STOP", "", "stop"),
        ("Re: offers", "Can you stop by on Friday?", ""),
    ],
)
def test_an_email_that_asks_to_unsubscribe(subject, body, keyword, ready):
    row = fake.reply(EMAIL, body, channel="email", subject=subject)
    assert row.keyword == keyword
    found = list(Suppression.objects.active().values_list("reason", "scope"))
    assert found == ([("email_unsubscribe", "marketing")] if keyword else [])


# Offers confirmation (D1)


def tick(channel, address):
    key = "sms_marketing" if channel == "sms" else "email_marketing"
    return consent.request(channel, address, "marketing", "chat", (key, 1), True).event


def test_a_text_tick_is_confirmed_by_yes(ready, run_jobs):
    tick("sms", PHONE)
    tick("sms", PHONE)  # a second chat sends nothing more
    run_jobs()
    (ask,) = sent(category="confirmation")
    assert (ask.system_key, ask.status, ask.from_address) == (
        "sms_confirm",
        "delivered",
        "+19045550190",
    )
    assert "Reply YES" in ask.body
    fake.reply(PHONE, "yes!")
    run_jobs()
    assert state("sms", PHONE) == "confirmed"
    assert [m.system_key for m in sent(category="confirmation")] == ["sms_confirm", "sms_signed_up"]
    fake.reply(PHONE, "YES")
    run_jobs()
    assert len(sent(category="confirmation")) == 2
    actions = set(ConsentEvent.objects.values_list("action", flat=True))
    assert {"requested", "confirm_sent", "confirmed"} <= actions


def test_an_email_tick_is_confirmed_only_by_the_button(ready, run_jobs, client):
    tick("email", EMAIL)
    run_jobs()
    (ask,) = sent(category="confirmation")
    link = ask.body.rsplit(" ", 1)[1]
    path = "/c/" + link.split("/c/")[1]
    page = client.get(path)
    assert page.status_code == 200
    assert b"Yes, send me offers" in page.content
    assert state("email", EMAIL) == "pending"  # a mail scanner's visit confirms nothing
    assert b"signed up" in client.post(path).content
    assert state("email", EMAIL) == "confirmed"
    assert b"signed up" in client.post(path).content
    assert b"no longer works" in client.get("/c/nonsense").content


def test_a_link_that_is_too_old_does_nothing(ready, run_jobs, client, time_machine):
    tick("email", EMAIL)
    run_jobs()
    path = "/c/" + sent(category="confirmation")[0].body.split("/c/")[1]
    time_machine.move_to(datetime.now(tz=ZoneInfo("UTC")) + timedelta(days=31))
    assert b"no longer works" in client.post(path).content
    assert state("email", EMAIL) == "pending"


def test_a_fresh_confirmation_ends_an_earlier_unsubscribe(ready, run_jobs, client):
    fake.reply(EMAIL, "unsubscribe", channel="email")
    tick("email", EMAIL)
    run_jobs()
    path = "/c/" + sent(category="confirmation")[0].body.split("/c/")[1]
    client.post(path)
    assert state("email", EMAIL) == "confirmed"
    assert not Suppression.objects.active().exists()


def test_a_stop_means_no_confirmation_and_no_confirming(ready, run_jobs):
    fake.reply(PHONE, "STOP")
    tick("sms", PHONE)
    run_jobs()
    assert sent(category="confirmation") == []


def test_without_the_texting_registration_the_confirmation_is_blocked(ready, run_jobs):
    tick("sms", PHONE)
    SiteSettings.objects.update(marketing_sms_enabled=False)
    run_jobs()
    (ask,) = sent(category="confirmation")
    assert (ask.status, ask.reason) == ("blocked", "sms_not_registered")
    assert state("sms", PHONE) == "none"
    assert confirmations.event_for("x") is None


def test_in_test_mode_only_listed_addresses_get_a_confirmation(ready, run_jobs):
    SiteSettings.objects.update(test_mode=True)
    TestAddress.objects.create(channel="sms", address=PHONE)
    tick("sms", PHONE)
    tick("email", EMAIL)
    run_jobs()
    assert {(m.channel, m.status) for m in sent(category="confirmation")} == {
        ("sms", "delivered"),
        ("email", "blocked"),
    }


def test_confirmations_are_capped_per_address(ready, run_jobs):
    SiteSettings.objects.update(visitor_per_address_day=1)
    tick("sms", PHONE)
    run_jobs()
    ConsentState.objects.update(status="none", confirm_sent_at=None)
    tick("sms", PHONE)
    run_jobs()
    assert [m.reason for m in sent(category="confirmation")] == ["", "frequency_cap"]
