"""D3 to D6: audiences, the marketing rules of the gate, the preview and sending."""

from datetime import UTC, datetime, timedelta

import pytest
import time_machine
from django.urls import reverse

from apps.consent import services as consent
from apps.consent.models import ConsentState
from apps.contacts.models import Contact, Group
from apps.contacts.services import add_method
from apps.core.models import ActivityEvent, Channel, SiteSettings, TestAddress
from apps.messaging import campaigns, gate, marketing, reconcile
from apps.messaging.models import Campaign, FakeCall, Message, Recipient, Template
from apps.messaging.providers import fake

SMS = Channel.SMS
TEN_AM = datetime(2027, 1, 5, 15, 0, tzinfo=UTC)  # a Tuesday, 10 AM Eastern
BODY = "King Heavy: hi {first_name|there}, 10% off excavators this week."


def phone(n):
    return f"+190455501{n:02d}"


def site(**fields):
    row = SiteSettings.load()
    wanted = {
        "test_mode": False,
        "marketing_sms_enabled": True,
        "twilio_service_marketing": "MG-test",
        "sms_per_second": 1000,
        **fields,
    }
    for name, value in wanted.items():
        setattr(row, name, value)
    row.save()
    return row


def person(n, *, yes=True, first="", tag="rented", address=None):
    contact = Contact.objects.create(first_name=first)
    address = address or phone(n)
    add_method(contact, "phone", address)
    if yes:
        confirm(address)
    if tag:
        contact.tags.add(tag)
    return contact


def confirm(address, channel=SMS):
    ConsentState.objects.create(
        channel=channel, address=address, purpose="marketing", status="confirmed"
    )


def campaign(**fields):
    values = {"name": "Spring", "channel": SMS, "body": BODY, "audience": {"tags": ["rented"]}}
    return Campaign.objects.create(**{**values, **fields})


def offer(to=None, **fields):
    return Message(
        channel=SMS,
        category="marketing",
        to_address=to or phone(1),
        body="Sale. Reply STOP to opt out.",
        **fields,
    )


def went(to, when):
    Message.objects.create(
        channel=SMS,
        category="marketing",
        to_address=to,
        status="delivered",
        claimed_at=when,
        idempotency_key=f"old:{to}:{when.isoformat()}",
    )


def statuses(row):
    return dict(row.recipients.values_list("address", "status"))


# Hours


@pytest.mark.parametrize(
    ("number", "now", "expected"),
    [
        # Clocks go forward: 9 AM Eastern is 13:00 UTC that day, not 14:00.
        ("+19045550101", "2027-03-14 06:00", "2027-03-14 13:00"),
        # Clocks go back: 9 AM Eastern is 14:00 UTC again.
        ("+19045550101", "2027-11-07 05:00", "2027-11-07 14:00"),
        ("+19045550101", "2027-01-06 00:59", "2027-01-06 00:59"),  # 7:59 PM
        ("+19045550101", "2027-01-06 01:00", "2027-01-06 14:00"),  # 8 PM waits
        ("+18502220100", "2027-01-05 14:00", "2027-01-05 14:00"),  # Tallahassee, Eastern
        ("+18504320100", "2027-01-05 14:00", "2027-01-05 14:00"),  # Pensacola: 8 AM there
        ("+12065550100", "2027-01-05 14:00", "2027-01-05 16:00"),  # Seattle: waits for 8 AM
    ],
)
def test_hours(number, now, expected):
    def at(text):
        return datetime.fromisoformat(text).replace(tzinfo=UTC)

    found = marketing.next_allowed(SMS, number, SiteSettings(), at(now))
    assert found == at(expected)


@pytest.mark.django_db
def test_email_at_three_in_the_morning_waits_for_nine(settings):
    settings.MARKETING_EMAIL_ENABLED = True
    confirm("ann@example.com", "email")
    message = Message(channel="email", category="marketing", to_address="ann@example.com")
    row = site(legal_name="Example LLC", postal_address="1 Example Road")
    night = datetime(2027, 1, 5, 8, 0, tzinfo=UTC)
    assert gate.check(message, row, night) == gate.Defer(datetime(2027, 1, 5, 14, tzinfo=UTC))


# Caps, footer, flag


@pytest.mark.django_db
@pytest.mark.parametrize("preloaded", [False, True])
def test_caps_of_a_day_and_of_31_days(preloaded):
    confirm(phone(1))
    row = site()

    def decide():
        facts = gate.Preloaded(SMS, [phone(1)], TEN_AM) if preloaded else None
        return gate.check(offer(), row, TEN_AM, facts)

    for hours in (1, 2):
        went(phone(1), TEN_AM - timedelta(hours=hours))
    assert decide() == gate.Allow()
    went(phone(1), TEN_AM - timedelta(hours=3))
    assert decide() == gate.Block("frequency_cap")  # three today
    Message.objects.all().delete()
    for days in (2, 9, 16, 30):
        went(phone(1), TEN_AM - timedelta(days=days))
    assert decide() == gate.Block("frequency_cap")  # four in 31 days
    with time_machine.travel(TEN_AM, tick=False):
        assert gate.check(offer(), row, TEN_AM + timedelta(days=2)) == gate.Allow()


@pytest.mark.django_db
def test_an_offer_text_must_say_how_to_stop():
    confirm(phone(1))
    bare = offer()
    bare.body = "Sale."
    assert gate.check(bare, site(), TEN_AM) == gate.Block("no_footer")
    assert marketing.body_for(SMS, "Sale.", {}, site()) == "Sale.\nReply STOP to opt out."
    said = "Sale. Text STOP to end."
    assert marketing.body_for(SMS, said, {}, site()) == said
    assert gate.check(offer(), site(marketing_sms_enabled=False), TEN_AM) == gate.Block(
        "sms_not_registered"
    )


# Audience and preview


@pytest.mark.django_db
def test_counts_are_the_gates_own_answers():
    site()
    ann = person(1, first="Ann")
    add_method(ann, "phone", phone(21))  # two numbers, one message
    person(2, yes=False)
    person(3)
    consent.withdraw(SMS, phone(3), "sms_stop", "all", "sms_reply")
    person(4)
    went(phone(4), TEN_AM - timedelta(days=1, hours=-1))
    went(phone(4), TEN_AM - timedelta(hours=2))
    went(phone(4), TEN_AM - timedelta(hours=3))
    bo = Contact.objects.create(first_name="Bo")
    bo.tags.add("rented")
    person(6, tag="other")  # not chosen
    group = Group.objects.create(name="Best")
    group.members.add(ann)

    row = campaign(audience={"tags": ["rented"], "groups": [group.pk]})
    found = campaigns.evaluate(row, now=TEN_AM)
    assert found.chosen == 5
    assert found.said_yes == 2  # an opt-out takes the yes back
    assert [r.address for r in found.receiving] == [phone(1)]
    assert {why: len(people) for why, people in found.left_out().items()} == {
        "no_consent": 1,
        "opted_out": 1,
        "frequency_cap": 1,
        "no_address": 1,
    }
    for checked in found.rows:  # one by one, the gate says the same
        decision = gate.check(
            offer(checked.address, contact=checked.contact), site(), TEN_AM, gate.Facts()
        )
        assert (decision.why if isinstance(decision, gate.Block) else "") == checked.why
    assert campaigns.cost(row, found, site()) == {"messages": 1, "segments": 1, "dollars": "0.01"}
    assert campaigns.evaluate(campaign(audience={}), now=TEN_AM).chosen == 0  # no choice, nobody


@pytest.mark.django_db
def test_a_test_goes_only_to_ourselves(clean_queue, make_user):
    site()
    person(1, first="Ann")
    user = make_user("Manager")
    TestAddress.objects.create(channel=SMS, address=phone(99))
    row = campaign()
    with pytest.raises(campaigns.NotAllowed):
        campaigns.send_test(row, user, phone(1))
    message = campaigns.send_test(row, user, phone(99))
    assert (message.category, message.campaign) == ("test", None)
    assert "hi Ann" in message.body
    assert message.body.endswith("Reply STOP to opt out.")


# Sending


@pytest.fixture
def ready(run_jobs, make_user):
    with time_machine.travel(TEN_AM, tick=False):
        site()
        yield run_jobs, make_user("Manager")


def test_send_now_goes_once_to_each_and_keeps_count(ready):
    run_jobs, manager = ready
    person(1, first="Ann")
    person(2)  # the fake refuses it
    person(3, yes=False)
    person(5)  # not delivered
    row = campaign()
    with pytest.raises(campaigns.NotAllowed, match="approved"):
        campaigns.schedule(row, manager, approved=False)
    row = campaigns.schedule(row, manager, approved=True)
    assert row.approved_by == manager
    with pytest.raises(campaigns.NotAllowed):  # a second press
        campaigns.schedule(row, manager, approved=True)
    run_jobs()
    campaigns.pump_all()
    campaigns.start(row.pk)
    run_jobs()
    assert sorted(FakeCall.objects.values_list("to", flat=True)) == [phone(1), phone(2), phone(5)]
    assert statuses(row) == {
        phone(1): "delivered",
        phone(2): "failed",
        phone(3): "skipped",
        phone(5): "failed",
    }
    row.refresh_from_db()
    assert row.status == "done"
    first = FakeCall.objects.get(to=phone(1))
    assert first.body == f"{BODY.replace('{first_name|there}', 'Ann')}\nReply STOP to opt out."

    fake.reply(phone(1), "How much for a week?")
    fake.reply(phone(5), "STOP")
    person_one, person_five = (row.recipients.get(address=phone(n)) for n in (1, 5))
    assert person_one.replied_at
    assert not person_one.opted_out_at
    assert person_five.opted_out_at
    assert not person_five.replied_at


def test_more_than_a_batch_all_go_once(ready, monkeypatch):
    run_jobs, manager = ready
    monkeypatch.setattr(campaigns, "BATCH", 2)
    site(sms_per_second=1, visitor_per_hour=30)
    monkeypatch.setattr("apps.messaging.send.time.sleep", lambda seconds: None)
    for n in range(10, 15):
        person(n)
    monkeypatch.setattr(campaigns, "BATCH", 100)
    row = campaigns.schedule(campaign(), manager, approved=True)
    run_jobs()
    campaigns.pump_all()
    run_jobs()
    assert FakeCall.objects.count() == 5
    assert Message.objects.filter(campaign=row).count() == 5


def test_a_scheduled_campaign_waits_and_keeps_to_the_hours(run_jobs, make_user):
    with time_machine.travel(TEN_AM, tick=False):
        site()
        person(1)
        manager = make_user("Manager")
        later = TEN_AM + timedelta(hours=11)  # 9 PM Eastern
        row = campaigns.schedule(campaign(), manager, approved=True, when=later)
        with pytest.raises(campaigns.NotAllowed, match="passed"):
            campaigns.schedule(campaign(), manager, approved=True, when=TEN_AM)
        campaigns.pump_all()
        assert not row.recipients.exists()
    with time_machine.travel(later, tick=False):
        campaigns.pump_all()
        run_jobs()
        message = Message.objects.get()
        assert message.status == "queued"
        assert message.not_before == datetime(2027, 1, 6, 14, 0, tzinfo=UTC)  # 9 AM
        assert not FakeCall.objects.exists()


def test_pause_resume_and_cancel(ready):
    run_jobs, manager = ready
    person(1)
    person(2)
    row = campaigns.schedule(campaign(), manager, approved=True)
    campaigns.start(row.pk)
    campaigns.pause(row, manager)
    run_jobs()
    assert not FakeCall.objects.exists()
    assert set(Message.objects.values_list("status", flat=True)) == {"queued"}
    campaigns.resume(row, manager)
    campaigns.cancel(row, manager)
    run_jobs()
    campaigns.pump_all()
    assert not FakeCall.objects.exists()
    assert set(statuses(row).values()) == {"skipped"}
    assert set(row.recipients.values_list("skip_reason", flat=True)) == {"cancelled"}
    verbs = set(ActivityEvent.objects.values_list("verb", flat=True))
    assert {"campaign.sent", "campaign.paused", "campaign.resumed", "campaign.cancelled"} <= verbs
    with pytest.raises(campaigns.NotAllowed):
        campaigns.resume(row, manager)


def test_an_opt_out_before_the_turn_comes_is_kept(ready):
    run_jobs, manager = ready
    person(1)
    row = campaigns.schedule(campaign(), manager, approved=True)
    campaigns.start(row.pk)
    consent.withdraw(SMS, phone(1), "sms_stop", "all", "sms_reply")
    run_jobs()
    assert not FakeCall.objects.exists()
    assert row.recipients.get().skip_reason == "opted_out"


def test_a_restored_database_sends_no_campaign_again(ready):
    run_jobs, manager = ready
    person(1)
    draft = campaign(name="Draft")
    booked = campaigns.schedule(
        campaign(name="Later"), manager, approved=True, when=TEN_AM + timedelta(hours=1)
    )
    sending = campaigns.schedule(campaign(name="Now"), manager, approved=True)
    campaigns.start(sending.pk)
    reconcile.after_restore()
    for row in (draft, booked, sending):
        row.refresh_from_db()
        assert row.status == "cancelled"
    site(sending_paused=False)
    with time_machine.travel(TEN_AM + timedelta(hours=2), tick=False):
        run_jobs()
        campaigns.pump_all()
        run_jobs()
    assert not FakeCall.objects.exists()
    assert sending.recipients.get().skip_reason == "restore"


@pytest.mark.django_db
def test_blockers_are_said_in_plain_words(make_user):
    manager = make_user("Manager")
    person(1)
    site(marketing_sms_enabled=False)
    with pytest.raises(campaigns.NotAllowed, match="not switched on"):
        campaigns.schedule(campaign(), manager, approved=True)
    email = campaign(channel="email", subject="Sale")
    with pytest.raises(campaigns.NotAllowed, match="legal name and postal address"):
        campaigns.schedule(email, manager, approved=True)


# Screens


def form_data(**fields):
    return {
        "name": "Spring",
        "channel": "sms",
        "start_from": "",
        "subject": "",
        "body": BODY,
        "tags": ["rented"],
        "source": "",
        "created_after": "",
        "created_before": "",
        **fields,
    }


def test_write_check_and_send_from_the_screens(clean_queue, client, sign_in, run_jobs):
    with time_machine.travel(TEN_AM, tick=False):
        site()
        person(1, first="Ann")
        person(2, yes=False)
        sign_in("Manager")
        add = reverse("admin:messaging_campaign_add")
        assert client.get(add).status_code == 200
        bad = client.post(add, form_data(body="Hi {machine}"))
        assert "cannot fill" in bad.content.decode()

        response = client.post(add, form_data())
        row = Campaign.objects.get()
        review = reverse("admin:messaging_campaign_review", args=[row.pk])
        assert response["Location"] == review
        page = client.get(review).content.decode()
        for words in ("hi Ann", "Have not said yes", "Estimated cost", "Send now"):
            assert words in page
        assert (
            client.get(reverse("admin:messaging_campaign_change", args=[row.pk])).status_code == 200
        )

        do = reverse("admin:messaging_campaign_do", args=[row.pk])
        client.post(do, {"do": "send"})
        row.refresh_from_db()
        assert row.status == "draft"  # the box was not ticked
        client.post(do, {"do": "send", "approved": "yes"})
        run_jobs()
        campaigns.pump_all()
        assert FakeCall.objects.get().to == phone(1)
        assert "Delivered" in client.get(review).content.decode()
        assert client.get(reverse("admin:messaging_campaign_changelist")).status_code == 200
        change = client.get(reverse("admin:messaging_campaign_change", args=[row.pk]))
        assert change["Location"] == review


@pytest.mark.django_db
def test_a_saved_message_can_be_the_start(client, sign_in):
    sign_in("Admin")
    saved = Template.objects.create(name="Offer", channel="sms", category="marketing", body="Sale")
    client.post(
        reverse("admin:messaging_campaign_add"), form_data(body="", start_from=saved.pk, tags=[])
    )
    assert Campaign.objects.get().body == "Sale"
    assert Recipient.objects.count() == 0


@pytest.mark.django_db
def test_staff_may_not_send(client, sign_in):
    sign_in("Staff")
    row = campaign()
    do = reverse("admin:messaging_campaign_do", args=[row.pk])
    assert client.post(do, {"do": "send", "approved": "yes"}).status_code == 403
