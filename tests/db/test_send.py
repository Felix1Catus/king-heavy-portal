"""B11: the send gate, the send job, the fake provider and a contact's message history."""

import pytest
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.consent import services as consent
from apps.consent.models import ConsentState, Suppression
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core.models import Channel, SiteSettings, TestAddress
from apps.messaging import gate, handlers, send
from apps.messaging.models import FakeCall, Message

PHONE = "+19045550101"
EMAIL = "sales@example.com"
Status = Message.Status
NOW = timezone.now()


def site(**fields):
    row = SiteSettings.load()
    for name, value in {"test_mode": False, **fields}.items():
        setattr(row, name, value)
    row.save()
    return row


def message(channel="email", to=EMAIL, category="staff", **fields):
    return Message(channel=channel, to_address=to, category=category, **fields)


def why(m, **settings_fields):
    decision = gate.check(m, site(**settings_fields), NOW)
    return decision.why if isinstance(decision, gate.Block) else type(decision).__name__


def confirm(channel, address):
    ConsentState.objects.create(
        channel=channel, address=address, purpose="marketing", status="confirmed"
    )


# The gate


@pytest.mark.django_db
def test_staff_alerts_are_allowed_by_text_and_email():
    assert why(message()) == "Allow"
    assert why(message("sms", PHONE)) == "Allow"


@pytest.mark.django_db
def test_addresses_that_cannot_be_written_to():
    assert why(message("sms", "+18005550101")) == "not_textable"
    assert why(message("email", "not an address")) == "bad_address"
    assert why(message("sms", PHONE), sms_from_alerts=PHONE) == "to_is_sender"


@pytest.mark.django_db
def test_pause_defers_everything_but_staff_alerts():
    assert why(message(), sending_paused=True) == "Allow"
    assert why(message(category="test"), sending_paused=True) == "Defer"


@pytest.mark.django_db
def test_test_mode_blocks_an_unlisted_address(settings):
    assert why(message(), test_mode=True) == "test_mode"
    TestAddress.objects.create(channel="email", address=EMAIL)
    assert why(message(), test_mode=True) == "Allow"
    settings.FORCE_TEST_MODE = True
    TestAddress.objects.all().delete()
    assert why(message()) == "test_mode"


@pytest.mark.django_db
def test_opt_outs():
    consent.withdraw("email", EMAIL, "email_unsubscribe", "marketing", "email_link")
    assert why(message()) == "Allow"  # offers only
    assert why(message(category="marketing")) == "unsubscribed"
    consent.withdraw("email", EMAIL, "manual", "all", "staff")
    assert why(message()) == "opted_out"


@pytest.mark.django_db
def test_test_sends_go_to_our_own_addresses_only(make_user):
    assert why(message(category="test")) == "not_a_test_address"
    assert why(message("sms", PHONE, "test"), alert_main_number=PHONE) == "Allow"
    make_user("Staff", EMAIL)
    assert why(message(category="test")) == "Allow"


@pytest.mark.django_db
def test_a_confirmation_the_portal_does_not_know_is_blocked():
    assert why(message(category="confirmation")) == "not_built"


@pytest.mark.django_db
def test_marketing_is_blocked_without_consent_or_by_do_not_contact():
    assert why(message(category="marketing")) == "no_consent"
    contact = Contact.objects.create(do_not_contact_at=NOW)
    assert why(message(category="marketing", contact=contact)) == "do_not_contact"


@pytest.mark.django_db
def test_marketing_email_needs_the_footer_and_the_server_switch(settings):
    confirm("email", EMAIL)
    offer = message(category="marketing")
    footer = {"legal_name": "Example Rentals LLC", "postal_address": "1 Example Road"}
    settings.MARKETING_EMAIL_ENABLED = False
    assert why(offer, **footer) == "email_not_ready"
    settings.MARKETING_EMAIL_ENABLED = True
    assert why(offer, legal_name="", postal_address="") == "email_not_ready"
    assert why(offer, **footer) in ("Allow", "Defer")  # by the hour the tests run at


@pytest.mark.django_db
def test_marketing_texts_are_blocked_whatever_the_settings_say():
    confirm("sms", PHONE)
    offer = message("sms", PHONE, "marketing", body="Sale. Reply STOP to opt out.")
    assert why(offer) == "sms_not_registered"
    on = {"marketing_sms_enabled": True, "twilio_service_marketing": "MG-test"}
    assert why(offer, **on) in ("Allow", "Defer")  # by the hour the tests run at


# The job


def queue(to=EMAIL, key="k", channel="email", category="staff", **fields):
    return send.queue(channel, category, to, key, "New lead", **fields)


def jobs_run(run_jobs, *messages):
    run_jobs()
    for m in messages:
        m.refresh_from_db()


def run_retries(run_jobs):
    """Make every waiting retry due, until none is left."""
    for _ in range(8):
        ProcrastinateJob.objects.filter(status="todo").update(scheduled_at=None)
        run_jobs()


def test_one_key_sends_once(run_jobs):
    site()
    first, second = queue(subject="Lead"), queue(subject="Lead")
    assert first == second
    jobs_run(run_jobs, first)
    assert (first.status, first.attempts, first.provider) == (Status.DELIVERED, 1, "fake")
    assert first.provider_id
    assert first.sent_at
    assert first.delivered_at
    queue()
    run_jobs()
    assert FakeCall.objects.count() == 1


def test_a_text_is_normalised_and_counted(run_jobs):
    site()
    m = queue("(904) 555-0101", channel="sms")
    assert (m.to_address, m.segments) == (PHONE, 1)
    jobs_run(run_jobs, m)
    assert m.status == Status.DELIVERED


def test_a_blocked_message_never_reaches_the_provider(run_jobs):
    bad = queue("nobody at all", key="bad")
    unlisted = queue(key="unlisted")
    jobs_run(run_jobs, bad, unlisted)
    assert (bad.status, bad.reason) == (Status.BLOCKED, "bad_address")
    assert (unlisted.status, unlisted.reason) == (Status.BLOCKED, "test_mode")
    assert not FakeCall.objects.exists()


def test_live_without_an_adapter_fails_at_once(run_jobs, settings):
    site()
    settings.PROVIDER_EMAIL = "live"
    m = queue()
    jobs_run(run_jobs, m)
    assert (m.status, m.reason, m.attempts) == (Status.FAILED, "not_configured", 1)


def test_a_fake_send_fails_where_fakes_do_not_deliver(run_jobs, settings):
    site()
    settings.FAKE_DELIVERS = False  # what prod has without FAKE_DELIVERS=1
    m = queue()
    jobs_run(run_jobs, m)
    assert (m.status, m.reason) == (Status.FAILED, "fake_provider")
    assert not FakeCall.objects.exists()


def test_not_sent_is_tried_again(run_jobs):
    site()
    m = queue("+19045550104", channel="sms")
    jobs_run(run_jobs, m)
    assert (m.status, m.attempts, m.reason) == (Status.QUEUED, 1, "429")
    run_retries(run_jobs)
    m.refresh_from_db()
    assert (m.status, m.attempts) == (Status.DELIVERED, 2)


def test_a_staff_alert_with_no_answer_stops_after_five_tries(run_jobs):
    site()
    m = queue("unknown@example.com")
    run_retries(run_jobs)
    m.refresh_from_db()
    assert (m.status, m.reason, m.attempts) == (Status.FAILED, "timeout", 5)
    assert FakeCall.objects.count() == 5


def test_anything_else_with_no_answer_is_never_resent(run_jobs, make_user):
    site()
    make_user("Staff", "unknown@example.com")
    m = queue("unknown@example.com", category="test")
    run_retries(run_jobs)
    m.refresh_from_db()
    assert (m.status, m.attempts) == (Status.UNKNOWN, 1)


@pytest.mark.parametrize(
    ("category", "status", "calls"),
    [("staff", Status.DELIVERED, 1), ("test", Status.UNKNOWN, 0)],
)
def test_a_run_that_died_while_sending(run_jobs, category, status, calls):
    site()
    m = queue(category=category)
    Message.objects.filter(pk=m.pk).update(status=Status.SENDING, attempts=1)
    jobs_run(run_jobs, m)
    assert m.status == status
    assert FakeCall.objects.count() == calls


def test_a_pause_keeps_the_message_waiting(run_jobs, make_user):
    site(sending_paused=True)
    make_user("Staff", EMAIL)
    m = queue(category="test")
    jobs_run(run_jobs, m)
    assert m.status == Status.QUEUED
    assert m.not_before
    assert ProcrastinateJob.objects.filter(status="todo", scheduled_at=m.not_before).exists()


@pytest.mark.parametrize(
    ("to", "channel", "status", "opted_out"),
    [
        ("+19045550102", "sms", Status.FAILED, []),
        ("+19045550105", "sms", Status.FAILED, []),
        ("+19045550106", "sms", Status.FAILED, ["sms_21610"]),
        ("bounce@example.com", "email", Status.BOUNCED, ["hard_bounce"]),
        ("complain@example.com", "email", Status.DELIVERED, ["complaint"]),
    ],
)
def test_the_fakes_failures(run_jobs, to, channel, status, opted_out):
    site()
    m = queue(to, channel=channel)
    jobs_run(run_jobs, m)
    assert m.status == status
    assert list(Suppression.objects.values_list("reason", flat=True)) == opted_out


@pytest.mark.django_db
def test_reports_only_move_a_message_forward():
    m = queue()
    Message.objects.filter(pk=m.pk).update(status=Status.DELIVERED)
    assert handlers.on_status(handlers.StatusEvent("fake", "x", m.pk, "sent"))
    m.refresh_from_db()
    assert m.status == Status.DELIVERED
    assert not handlers.on_status(handlers.StatusEvent("fake", "nothing", None, "sent"))


# The contact page


@pytest.mark.django_db
def test_the_contact_page_shows_messages_but_not_our_alerts(client, sign_in):
    sign_in("Staff")
    contact = Contact.objects.create(first_name="Sam")
    add_method(contact, "email", "sam@example.com")
    send.queue(Channel.EMAIL, "visitor", "sam@example.com", "a", "<b>Your quote</b>")
    send.queue(Channel.EMAIL, "staff", "sam@example.com", "b", "Internal alert")
    page = client.get(reverse("admin:contacts_contact_change", args=[contact.pk]))
    assert "&lt;b&gt;Your quote&lt;/b&gt;" in page.content.decode()
    assert "Internal alert" not in page.content.decode()
