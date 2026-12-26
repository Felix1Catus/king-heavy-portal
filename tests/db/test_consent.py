"""A16: consent and opt-outs, one test per rule of backend.md section 5."""

import threading
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, connections, transaction
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.consent import services
from apps.consent.history import events_for, opt_outs_for
from apps.consent.models import (
    ConsentEvent,
    ConsentState,
    ConsentText,
    Immutable,
    Suppression,
)
from apps.contacts.models import Contact, ContactMethod
from apps.contacts.services import (
    add_method,
    delete_method,
    do_not_contact,
    lift_do_not_contact,
    save_method,
)
from apps.core.models import ActivityEvent, SiteSettings

PHONE = "+19045550100"
EMAIL = "ann@example.com"
KEYS = {
    ("sms", "quote"): "sms_quote",
    ("sms", "marketing"): "sms_marketing",
    ("email", "marketing"): "email_marketing",
}
ADDRESS = {"sms": PHONE, "email": EMAIL}
OFFERS = [("sms", "marketing"), ("email", "marketing")]


@pytest.fixture(autouse=True)
def _wording(request, db):
    """Version 1 of each box, published; offers by text are set up."""
    # A test that flushes the database must have done so before rows are written.
    if flushing := {"run_jobs", "clean_queue"} & set(request.fixturenames):
        request.getfixturevalue(flushing.pop())
    for key in ConsentText.Key.values:
        ConsentText.objects.create(key=key, body=f"Words for {key}", published_at=timezone.now())
    SiteSettings.load()
    SiteSettings.objects.update(marketing_sms_enabled=True, twilio_service_marketing="MGtest")


def tick(channel="sms", purpose="quote", *, ticked=True, address=None, version=1, **kwargs):
    return services.request(
        channel,
        address or ADDRESS[channel],
        purpose,
        kwargs.pop("source", "chat"),
        (KEYS[channel, purpose], version),
        ticked,
        **kwargs,
    )


def status(channel="sms", purpose="quote", address=None):
    row = ConsentState.objects.filter(
        channel=channel, address=address or ADDRESS[channel], purpose=purpose
    ).first()
    return row.status if row else "none"


def stop(channel="sms", reason="sms_stop", scope="all", source="sms_reply", **kwargs):
    return services.withdraw(channel, ADDRESS[channel], reason, scope, source, **kwargs)


def set_state(channel, purpose, **fields):
    ConsentState.objects.update_or_create(
        channel=channel, address=ADDRESS[channel], purpose=purpose, defaults=fields
    )


def confirmation_jobs():
    jobs = ProcrastinateJob.objects.filter(task_name="consent.send_confirmation")
    return [job.args["event_id"] for job in jobs.order_by("pk")]


def contact_with(*addresses, **fields):
    contact = Contact.objects.create(first_name="Ann", **fields)
    for kind, value in addresses:
        add_method(contact, kind, value)
    return contact


def opted_out():
    return sorted(Suppression.objects.active().values_list("channel", "address", "reason", "scope"))


# Recording a box


@pytest.mark.parametrize(("channel", "purpose"), KEYS)
def test_an_unticked_box_is_recorded_and_changes_nothing(channel, purpose):
    before = confirmation_jobs()
    result = tick(channel, purpose, ticked=False)
    assert (result.event.action, result.event.box_checked) == ("requested", False)
    assert not ConsentState.objects.exists()
    assert not result.tell_start
    set_state(channel, purpose, status="confirmed")
    tick(channel, purpose, ticked=False)
    assert status(channel, purpose) == "confirmed"
    assert ConsentEvent.objects.count() == 2
    assert confirmation_jobs() == before


def test_a_ticked_quote_box_consents_and_keeps_the_proof():
    contact = contact_with(("phone", PHONE))
    result = tick(
        address="(904) 555-0100",
        ip="203.0.113.9",
        user_agent="Test browser",
        page_url="https://example.com/quote",
        chat_session=77,
    )
    event = result.event
    assert status() == "confirmed"
    assert (event.address, event.text.version, event.text.key) == (PHONE, 1, "sms_quote")
    assert (event.ip, event.user_agent, event.page_url, event.chat_session_id) == (
        "203.0.113.9",
        "Test browser",
        "https://example.com/quote",
        77,
    )
    assert event.contact_id == contact.pk
    assert confirmation_jobs() == []  # a quote needs no confirmation


@pytest.mark.parametrize(("channel", "purpose"), OFFERS)
def test_a_ticked_offers_box_only_waits_for_a_confirmation(channel, purpose):
    before = timezone.now()
    result = tick(channel, purpose)
    row = ConsentState.objects.get(channel=channel, purpose=purpose)
    assert row.status == "pending"
    assert before + timedelta(days=30) <= row.pending_expires_at
    assert row.pending_expires_at <= timezone.now() + timedelta(days=30)
    assert row.confirm_sent_at is None
    assert confirmation_jobs() == [result.event.pk]  # one, deferred; nothing is rendered here


@pytest.mark.parametrize(("channel", "purpose"), OFFERS)
@pytest.mark.parametrize(
    "standing",
    [
        {"status": "confirmed"},
        {"status": "pending", "pending_expires_at": timedelta(days=1)},
        {
            "status": "pending",
            "pending_expires_at": timedelta(days=-1),
            "sent": timedelta(hours=23),
        },
        {"status": "none", "sent": timedelta(hours=1)},
        {"status": "withdrawn", "sent": timedelta(hours=1)},
    ],
    ids=[
        "confirmed",
        "waiting",
        "sent under a day ago",
        "failed state, just sent",
        "just opted out",
    ],
)
def test_a_tick_that_asks_nothing_new_is_only_recorded(channel, purpose, standing):
    fields = dict(standing)
    if expires := fields.pop("pending_expires_at", None):
        fields["pending_expires_at"] = timezone.now() + expires
    if sent := fields.pop("sent", None):
        fields["confirm_sent_at"] = timezone.now() - sent
    set_state(channel, purpose, **fields)
    before = ConsentState.objects.values().get()
    tick(channel, purpose)
    assert ConsentState.objects.values().get() == before
    assert confirmation_jobs() == []
    assert ConsentEvent.objects.count() == 1


@pytest.mark.parametrize(
    "standing",
    [
        {"status": "none"},
        {"status": "withdrawn"},
        {"status": "pending", "expired": True},
    ],
    ids=["never asked", "opted out before", "wait ran out"],
)
def test_otherwise_it_waits_again_and_one_confirmation_is_queued(standing):
    fields = {"status": standing["status"], "confirm_sent_at": timezone.now() - timedelta(hours=25)}
    if standing.get("expired"):
        fields["pending_expires_at"] = timezone.now() - timedelta(minutes=1)
    set_state("email", "marketing", **fields)
    result = tick("email", "marketing")
    assert status("email", "marketing") == "pending"
    assert confirmation_jobs() == [result.event.pk]
    tick("email", "marketing")  # again, straight away
    assert confirmation_jobs() == [result.event.pk]


@pytest.mark.parametrize("reason", ["sms_stop", "sms_21610"])
@pytest.mark.parametrize("purpose", ["quote", "marketing"])
def test_while_a_stop_stands_a_tick_is_only_recorded(reason, purpose):
    stop(reason=reason)
    result = tick("sms", purpose)
    assert result.tell_start
    assert result.event.box_checked
    assert status("sms", purpose) == "withdrawn"
    assert confirmation_jobs() == []
    assert not tick("sms", purpose, ticked=False).tell_start


@pytest.mark.parametrize(
    ("channel", "reason"),
    [
        ("sms", "do_not_contact"),
        ("sms", "manual"),
        ("email", "hard_bounce"),
        ("email", "complaint"),
    ],
)
def test_nor_does_a_tick_count_while_anything_stops_everything(channel, reason):
    stop(channel, reason=reason, source="staff")
    purpose = "quote" if channel == "sms" else "marketing"
    result = tick(channel, purpose)
    assert status(channel, purpose) == "withdrawn"
    assert not result.tell_start
    assert confirmation_jobs() == []


def test_an_unsubscribed_address_may_ask_again_by_email():
    stop("email", reason="email_unsubscribe", scope="marketing", source="email_link")
    set_state("email", "marketing", status="withdrawn")
    tick("email", "marketing")
    assert status("email", "marketing") == "pending"
    assert len(confirmation_jobs()) == 1
    assert Suppression.objects.active().exists()  # a tick lifts nothing


@pytest.mark.parametrize("version", [2, "latest", None])
@pytest.mark.parametrize(("channel", "purpose"), KEYS)
def test_an_unknown_wording_version_is_recorded_without_effect(channel, purpose, version):
    result = tick(channel, purpose, version=version)
    assert result.event.text is None
    assert result.event.evidence["unknown_wording"]["version"] == str(version)
    assert not ConsentState.objects.exists()
    assert confirmation_jobs() == []


def test_a_draft_version_is_unknown_until_published():
    ConsentText.objects.create(key="sms_quote", body="New words")
    assert tick(version=2).event.text is None
    assert status() == "none"
    assert tick(version=1).event.text.version == 1  # an older published one still counts
    assert status() == "confirmed"


@pytest.mark.parametrize(
    "setting", [{"marketing_sms_enabled": False}, {"twilio_service_marketing": ""}]
)
def test_offers_by_text_wait_for_their_registration_and_email_does_not(setting):
    SiteSettings.objects.update(**setting)
    assert not services.offers_sms_available()
    tick("sms", "marketing")
    assert status("sms", "marketing") == "none"
    assert confirmation_jobs() == []
    assert ConsentEvent.objects.filter(channel="sms", box_checked=True).exists()  # recorded
    tick("email", "marketing")
    assert status("email", "marketing") == "pending"
    tick("sms", "quote")
    assert status("sms", "quote") == "confirmed"


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"address": "not a number"}, "not a phone number"),
        ({"source": "sms_reply"}, "no box is shown by"),
    ],
)
def test_a_request_that_makes_no_sense_is_refused(changes, why):
    with pytest.raises(ValueError, match=why):
        tick(**changes)
    assert not ConsentEvent.objects.exists()


def test_wording_for_another_box_is_refused():
    with pytest.raises(ValueError, match="is not for"):
        services.request("sms", PHONE, "quote", "chat", ("sms_marketing", 1), True)
    assert not ConsentEvent.objects.exists()


def test_a_confirmation_that_could_not_go_lets_a_later_tick_try_again():
    first = tick("email", "marketing").event
    services.confirmation_failed(first.pk)
    row = ConsentState.objects.get()
    assert (row.status, row.pending_expires_at, row.confirm_sent_at) == ("none", None, None)
    second = tick("email", "marketing").event
    assert confirmation_jobs() == [first.pk, second.pk]


def test_a_late_failure_does_not_touch_what_happened_since():
    event = tick("email", "marketing").event
    stop("email", reason="hard_bounce", source="email_link")
    services.confirmation_failed(event.pk)
    assert status("email", "marketing") == "withdrawn"


def test_a_confirmation_the_gate_refuses_ends_the_wait(run_jobs):
    tick("email", "marketing")  # test mode is on and nobody is on the test list
    assert status("email", "marketing") == "pending"
    run_jobs()
    assert status("email", "marketing") == "none"


def test_a_request_rolled_back_leaves_no_job(clean_queue):
    class Undo(Exception):
        pass

    def request_then_fail():
        with transaction.atomic():
            tick("email", "marketing")
            assert len(confirmation_jobs()) == 1
            raise Undo

    with pytest.raises(Undo):
        request_then_fail()
    assert confirmation_jobs() == []
    assert not ConsentEvent.objects.exists()


# Opting out


def test_an_opt_out_from_everything_ends_every_consent_on_that_channel():
    set_state("sms", "quote", status="confirmed")
    set_state("sms", "marketing", status="pending", pending_expires_at=timezone.now())
    set_state("email", "marketing", status="confirmed")
    row = stop(inbound=41)
    assert opted_out() == [("sms", PHONE, "sms_stop", "all")]
    assert (status("sms", "quote"), status("sms", "marketing")) == ("withdrawn", "withdrawn")
    assert status("email", "marketing") == "confirmed"  # the email address is not the phone
    events = ConsentEvent.objects.filter(action="withdrawn")
    assert sorted(e.purpose for e in events) == ["marketing", "quote"]
    assert {(e.source, e.inbound_id, e.evidence["reason"]) for e in events} == {
        ("sms_reply", 41, "sms_stop")
    }
    [logged] = ActivityEvent.objects.filter(verb="consent.withdrawn")
    assert (logged.object_id, logged.data["reason"]) == (str(row.pk), "sms_stop")
    assert PHONE not in str(logged.data)


def test_an_opt_out_from_offers_leaves_the_quote():
    set_state("sms", "quote", status="confirmed")
    set_state("sms", "marketing", status="confirmed")
    stop(reason="manual", scope="marketing", source="staff")
    assert (status("sms", "quote"), status("sms", "marketing")) == ("confirmed", "withdrawn")


def test_the_same_opt_out_twice_stands_once_and_is_written_down_twice():
    first = stop()
    assert stop().pk == first.pk
    assert Suppression.objects.count() == 1
    assert ConsentEvent.objects.filter(action="withdrawn", purpose="quote").count() == 2


def test_an_offers_only_opt_out_is_widened():
    stop(reason="manual", scope="marketing", source="staff")
    stop(reason="manual", scope="all", source="staff")
    assert opted_out() == [("sms", PHONE, "manual", "all")]


@pytest.mark.parametrize(
    ("channel", "typed", "stored"),
    [
        ("sms", "1 (904) 555-0100", PHONE),
        ("email", " <Ann@Example.COM> ", EMAIL),
        ("sms", "Short Code 12", "short code 12"),  # kept as it came rather than lost
    ],
)
def test_an_opt_out_is_kept_against_the_normalised_address(channel, typed, stored):
    services.withdraw(channel, typed, "manual", "all", "staff")
    assert Suppression.objects.get().address == stored


@pytest.mark.parametrize(
    ("channel", "reason"),
    [("email", "sms_stop"), ("sms", "complaint"), ("sms", "email_unsubscribe"), ("sms", "because")],
)
def test_a_reason_belongs_to_its_channel(channel, reason):
    with pytest.raises(ValueError, match=r"\S"):
        services.withdraw(channel, ADDRESS[channel], reason, "all", "staff")
    assert not Suppression.objects.exists()


# Do not contact


def test_do_not_contact_opts_out_every_address_on_both_channels(make_user):
    staff = make_user("Staff")
    contact = contact_with(("phone", PHONE), ("phone", "9045550101"), ("email", EMAIL))
    do_not_contact(contact, staff)
    contact.refresh_from_db()
    assert (contact.do_not_contact_by, contact.do_not_contact_at is not None) == (staff, True)
    assert opted_out() == [
        ("email", EMAIL, "do_not_contact", "all"),
        ("sms", PHONE, "do_not_contact", "all"),
        ("sms", "+19045550101", "do_not_contact", "all"),
    ]
    first = contact.do_not_contact_at
    do_not_contact(contact, make_user("Admin"))  # again: the first time and person stay
    contact.refresh_from_db()
    assert (contact.do_not_contact_at, contact.do_not_contact_by) == (first, staff)


def test_an_address_added_to_such_a_contact_is_opted_out(make_user):
    contact = contact_with()
    do_not_contact(contact, make_user("Staff"))
    contact.refresh_from_db()
    add_method(contact, "email", "New@example.com")
    method = add_method(contact, "phone", "9045550102")
    assert opted_out() == [
        ("email", "new@example.com", "do_not_contact", "all"),
        ("sms", "+19045550102", "do_not_contact", "all"),
    ]
    method.value = "+19045550103"  # and so is a number changed later
    method.full_clean()
    save_method(method)
    assert ("sms", "+19045550103", "do_not_contact", "all") in opted_out()
    assert ("sms", "+19045550102", "do_not_contact", "all") in opted_out()


def test_an_opt_out_survives_deleting_and_adding_the_contact_again(make_user):
    contact = contact_with(("phone", PHONE), ("email", EMAIL))
    set_state("sms", "quote", status="confirmed")
    do_not_contact(contact, make_user("Admin"))
    history = ConsentEvent.objects.count()
    contact.delete()
    assert not ContactMethod.objects.exists()
    assert ConsentEvent.objects.count() == history
    again = contact_with(("phone", "(904) 555-0100"), ("email", EMAIL))
    assert len(opted_out()) == 2
    assert status() == "withdrawn"
    assert tick().event.contact_id == again.pk
    assert status() == "withdrawn"
    assert events_for(again).count() == history + 1
    assert opt_outs_for(again).count() == 2


def test_removing_a_number_leaves_its_opt_out():
    contact = contact_with(("phone", PHONE))
    stop()
    delete_method(contact.methods.get())
    assert opted_out() == [("sms", PHONE, "sms_stop", "all")]


# Lifting


def lifted_state(row):
    row.refresh_from_db()
    return row.lifted_at is not None


@pytest.mark.parametrize(
    ("channel", "reason", "how"),
    [
        ("sms", "sms_stop", "sms_reply"),
        ("sms", "sms_21610", "sms_reply"),
        ("email", "email_unsubscribe", "email_link"),
        ("email", "hard_bounce", "staff"),
        ("sms", "manual", "staff"),
        ("email", "manual", "staff"),
        ("sms", "do_not_contact", "staff"),
    ],
)
def test_a_lift_never_gives_consent_back(make_user, channel, reason, how):
    purposes = services.PURPOSES[channel]
    for purpose in purposes:
        set_state(channel, purpose, status="confirmed")
    row = stop(channel, reason=reason, source=how)
    actor = make_user("Admin") if how == "staff" else None
    services.lift(row, how, actor=actor, note="asked to hear from us again")
    assert lifted_state(row)
    assert {status(channel, purpose) for purpose in purposes} == {"withdrawn"}
    assert ConsentEvent.objects.filter(action="lifted").count() == len(purposes)
    assert ActivityEvent.objects.filter(verb="consent.lifted").count() == 1


@pytest.mark.parametrize(
    ("channel", "reason", "wrong"),
    [
        ("sms", "sms_stop", ["staff", "email_link", "chat", "website_form", "paper"]),
        ("sms", "sms_21610", ["staff", "email_link", "chat"]),
        ("email", "email_unsubscribe", ["staff", "sms_reply", "website_form"]),
        ("email", "hard_bounce", ["sms_reply", "email_link"]),
        ("email", "complaint", ["staff", "sms_reply", "email_link", "chat"]),
        ("sms", "do_not_contact", ["sms_reply", "email_link"]),
        ("sms", "manual", ["sms_reply", "chat"]),
    ],
)
def test_each_opt_out_is_lifted_only_its_own_way(make_user, channel, reason, wrong):
    row = stop(channel, reason=reason, source="staff")
    owner = make_user("owner")
    for source in wrong:
        with pytest.raises(services.CannotLift):
            services.lift(row, source, actor=owner, note="please")
    assert not lifted_state(row)


@pytest.mark.parametrize(
    ("role", "note"), [(None, "why"), ("Manager", "why"), ("Staff", "why"), ("Admin", "  ")]
)
def test_only_an_admin_with_a_reason_lifts(make_user, role, note):
    row = stop(reason="manual", source="staff")
    with pytest.raises(services.CannotLift):
        services.lift(row, "staff", actor=make_user(role) if role else None, note=note)
    assert not lifted_state(row)


def test_start_lifts_the_stop_and_nothing_else():
    set_state("sms", "quote", status="confirmed")
    stopped, carrier = stop(), stop(reason="sms_21610")
    kept = stop(reason="manual", source="staff")
    services.lift_by_start("(904) 555-0100", inbound=5)
    assert lifted_state(stopped)
    assert lifted_state(carrier)
    assert not lifted_state(kept)
    assert status() == "withdrawn"
    assert tick().event.pk  # the manual opt-out still stands
    assert status() == "withdrawn"


def test_after_start_a_new_tick_consents_again():
    set_state("sms", "quote", status="confirmed")
    stop()
    services.lift_by_start(PHONE)
    assert status() == "withdrawn"
    result = tick()
    assert not result.tell_start
    assert status() == "confirmed"


def test_lifting_do_not_contact_is_done_on_the_contact(make_user):
    admin = make_user("Admin")
    contact = contact_with(("phone", PHONE), ("email", EMAIL))
    set_state("sms", "quote", status="confirmed")
    stop()  # their own STOP, which is not part of Do not contact
    do_not_contact(contact, admin)
    row = Suppression.objects.get(channel="sms", reason="do_not_contact")
    with pytest.raises(services.CannotLift, match="on the contact"):
        services.lift(row, "staff", actor=admin, note="mistake")
    for who, note in [(make_user("Manager"), "mistake"), (admin, " ")]:
        with pytest.raises(services.CannotLift):
            lift_do_not_contact(contact, who, note)
    lift_do_not_contact(contact, admin, "marked by mistake")
    contact.refresh_from_db()
    assert (contact.do_not_contact_at, contact.do_not_contact_by) == (None, None)
    assert opted_out() == [("sms", PHONE, "sms_stop", "all")]
    assert status() == "withdrawn"
    add_method(contact, "phone", "9045550104")
    assert not Suppression.objects.active("sms", "+19045550104").exists()


# The record


def event():
    return tick().event


def refused(change):
    """The database itself says no."""
    with pytest.raises(IntegrityError), transaction.atomic():
        change()


def test_consent_history_cannot_be_updated_or_deleted():
    row = event()
    row.action = "confirmed"
    with pytest.raises(Immutable):
        row.save()
    with pytest.raises(Immutable):
        row.delete()
    rows = ConsentEvent.objects.filter(pk=row.pk)
    refused(lambda: rows.update(address="+19045550199"))
    refused(rows.delete)
    with connection.cursor() as cursor:
        refused(lambda: cursor.execute("UPDATE consent_consentevent SET box_checked = false"))
        refused(lambda: cursor.execute("DELETE FROM consent_consentevent"))
    assert ConsentEvent.objects.get(pk=row.pk).address == PHONE


def test_only_the_retention_purge_may_delete_history_and_never_change_it():
    row = event()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL portal.allow_purge = 'on'")
        refused(lambda: ConsentEvent.objects.filter(pk=row.pk).update(source="staff"))
        ConsentEvent.objects.filter(pk=row.pk).delete()
        cursor.execute("SET LOCAL portal.allow_purge = 'off'")
    assert not ConsentEvent.objects.exists()


def test_published_wording_never_changes():
    wording = ConsentText.objects.get(key="sms_quote")
    wording.body = "Other words"
    with pytest.raises(Immutable):
        wording.save()
    with pytest.raises(Immutable):
        wording.delete()
    rows = ConsentText.objects.filter(pk=wording.pk)
    refused(lambda: rows.update(body="Other words"))
    refused(lambda: rows.update(published_at=None))
    refused(rows.delete)
    draft = ConsentText.objects.create(key="sms_quote", body="Draft")
    assert draft.version == 2
    draft.body = "Draft, reworded"
    draft.save()
    draft.delete()


def test_an_opt_out_is_never_deleted():
    row = stop()
    with pytest.raises(Immutable):
        row.delete()
    refused(Suppression.objects.all().delete)
    assert Suppression.objects.count() == 1


# Publishing


def test_publishing_makes_the_next_version_current(make_user):
    admin = make_user("Admin")
    second = ConsentText.objects.create(key="sms_quote", body="Second")
    third = ConsentText.objects.create(key="sms_quote", body="Third")
    services.publish(third, admin)
    third.refresh_from_db()
    assert (third.published_by, third.published_at is not None) == (admin, True)
    for wording, why in [(third, "already"), (second, "newer version")]:
        with pytest.raises(services.NotPublishable, match=why):
            services.publish(wording, admin)
    with pytest.raises(services.NotPublishable, match="no words"):
        services.publish(ConsentText.objects.create(key="sms_quote", body=" "), admin)
    [logged] = ActivityEvent.objects.filter(verb="consent_text.published")
    assert logged.data == {"key": "sms_quote", "version": 3}


# Two at once


def test_the_address_lock_is_held_until_the_write_commits():
    """The send gate (B11) takes this lock, so it cannot read across a half-made opt-out."""
    stop()
    other = connections.create_connection("default")
    try:
        with other.cursor() as cursor:
            cursor.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", [f"sms:{PHONE}"]
            )
            assert cursor.fetchone() == (False,)
    finally:
        other.close()


def test_a_tick_waits_for_an_opt_out_in_progress(clean_queue):
    results, started = [], threading.Event()

    def other_request():
        started.set()
        try:
            results.append(tick())
        finally:
            connections.close_all()

    with transaction.atomic():
        stop()
        thread = threading.Thread(target=other_request)
        thread.start()
        started.wait(5)
        thread.join(0.5)
        assert thread.is_alive(), "it should be waiting for the lock"
    thread.join(10)
    assert results[0].tell_start
    assert status() == "withdrawn"
