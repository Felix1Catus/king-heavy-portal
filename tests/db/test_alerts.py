"""B12: alerts to the team for new leads, and the reminder for one nobody has contacted."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.models import SiteSettings, TestAddress
from apps.leads import alerts
from apps.leads.models import Alert, Lead
from apps.leads.tasks import queue_alerts, remind_uncontacted, sweep_partial_leads
from apps.messaging.models import FakeCall, Message

from .alert_helpers import MAIN, new_lead, outcomes, site

EASTERN = ZoneInfo("America/New_York")
NOON = datetime(2026, 12, 28, 12, 0, tzinfo=EASTERN)


@pytest.fixture
def team(make_user):
    make_user("owner", "owner@example.com")
    make_user("Staff", "sam@example.com")
    make_user("Driver", "dee@example.com")  # not told: an alert names the customer
    gone = make_user("Staff", "gone@example.com")
    User.objects.filter(pk=gone.pk).update(is_active=False)


EVERYONE = {"owner@example.com", "sam@example.com", "office@example.com", MAIN}


def test_every_active_staff_user_is_emailed_and_the_main_number_texted_once(team, run_jobs):
    site(alert_extra_emails=["office@example.com", "SAM@example.com"])
    lead = new_lead(source="chat")
    queue_alerts.defer(lead_id=lead.pk)  # a second job for the same lead
    run_jobs()
    lead.refresh_from_db()
    assert lead.alert_queued_at
    assert {c.to.casefold() for c in FakeCall.objects.all()} == EVERYONE
    assert FakeCall.objects.count() == 4
    assert set(Alert.objects.values_list("status", flat=True)) == {"delivered"}
    email = Message.objects.get(to_address="owner@example.com")
    assert email.subject == "New lead: Marcus Bell, machine not chosen"
    assert f"/admin/leads/lead/{lead.pk}/change/" in email.body
    assert "(904) 555-0142" in Message.objects.get(to_address=MAIN).body
    assert not Alert.recent_failures().exists()


def test_test_mode_shows_who_was_not_told(team, run_jobs):
    site(test_mode=True)
    TestAddress.objects.create(channel="email", address="owner@example.com")
    lead = new_lead()
    run_jobs()
    got = outcomes(lead=lead)
    assert got["owner@example.com"] == ("delivered", "")
    assert got["sam@example.com"] == ("failed", "test_mode")
    assert got[MAIN] == ("failed", "test_mode")


@pytest.mark.parametrize("number", ["", MAIN])
def test_an_untested_main_number_is_a_failed_alert(number, team, run_jobs):
    site(alert_main_number=number, alert_main_number_tested_at=None)
    lead = new_lead()
    run_jobs()
    assert outcomes(lead=lead, channel="sms") == {number: ("failed", "main_number_untested")}
    assert outcomes(lead=lead)["sam@example.com"] == ("delivered", "")


def test_an_unfinished_chat_alerts_once_the_visitor_is_quiet(team, run_jobs):
    from apps.chat.models import ChatSession
    from apps.flows.models import CHAT, Flow

    site()
    now = timezone.now()
    session = ChatSession.objects.create(
        token_hash="t",
        flow_version=Flow.objects.get(key=CHAT).published,
        state={},
        last_seen_at=now,
        expires_at=now + timedelta(hours=24),
    )
    lead = Lead.objects.create(phone="+19045550142", source="chat", chat_session=session)
    sweep_partial_leads(0)
    run_jobs()
    assert not Alert.objects.exists()
    with time_machine.travel(now + timedelta(minutes=11), tick=False):
        sweep_partial_leads(0)
        sweep_partial_leads(0)
    run_jobs()
    lead.refresh_from_db()
    assert lead.alert_queued_at
    assert Alert.objects.count() == 3


def test_the_sweep_finds_a_lead_whose_job_never_came(team, run_jobs):
    site()
    Lead.objects.create(phone="+19045550142", source="chat", complete=True)
    sweep_partial_leads(0)
    run_jobs()
    assert Alert.objects.count() == 3


def test_a_flood_is_bundled(team, run_jobs):
    site(alert_bundle_over_per_hour=2)
    for number in range(4):
        new_lead(phone=f"+1904555014{number}")
    run_jobs()
    assert Alert.objects.filter(kind="new_lead").count() == 2 * 3
    assert Alert.objects.filter(kind="bundle").count() == 3  # once, not once per lead
    assert not Lead.objects.filter(alert_queued_at=None).exists()


def told_ago(minutes, **fields):
    """A lead the team was told of `minutes` before noon."""
    lead = Lead.objects.create(phone="+19045550142", name="Ann Lee", **fields)
    Lead.objects.filter(pk=lead.pk).update(alert_queued_at=NOON - timedelta(minutes=minutes))
    return lead


@time_machine.travel(NOON, tick=False)
def test_an_uncontacted_lead_is_alerted_once_more(team, run_jobs):
    site()
    late = told_ago(31)
    told_ago(10)  # too soon
    told_ago(31, status="contacted")
    told_ago(31, status="no_connect")
    told_ago(60 * 24 * 4)  # old
    remind_uncontacted(0)
    remind_uncontacted(0)
    run_jobs()
    assert set(Alert.objects.values_list("lead", "kind")) == {(late.pk, "reminder")}
    assert FakeCall.objects.count() == 3
    email = Message.objects.get(to_address="sam@example.com")
    assert email.subject.startswith("NOT CONTACTED YET: New lead: Ann Lee")
    assert Message.objects.get(to_address=MAIN).body.startswith("NOT CONTACTED YET: ")


@pytest.mark.parametrize(
    ("hour", "minutes", "reminded"),
    [(3, 30, False), (6, 30, False), (7, 30, True), (1, 30, True), (12, 0, False)],
)
def test_reminders_keep_business_hours_and_can_be_switched_off(hour, minutes, reminded, team):
    site(follow_up_reminder_minutes=minutes)  # open 07:00 to 02:00
    moment = NOON.replace(hour=hour)
    lead = Lead.objects.create(phone="+19045550142")
    Lead.objects.filter(pk=lead.pk).update(alert_queued_at=moment - timedelta(hours=1))
    with time_machine.travel(moment, tick=False):
        alerts.remind_uncontacted()
    lead.refresh_from_db()
    assert bool(lead.reminded_at) == reminded


def test_the_test_alert_proves_the_main_number(client, sign_in, run_jobs):
    site(test_mode=True, alert_main_number_tested_at=None)
    TestAddress.objects.create(channel="sms", address=MAIN)
    TestAddress.objects.create(channel="email", address="admin@example.com")
    sign_in("Admin", "admin@example.com")
    page = client.get(reverse("admin:leads_alert_changelist")).content.decode()
    assert "Send test alert" in page
    client.post(reverse("admin:leads_alert_test"))
    run_jobs()
    assert outcomes(kind="test") == {
        "admin@example.com": ("delivered", ""),
        MAIN: ("delivered", ""),
    }
    assert SiteSettings.load().alert_main_number_tested_at


def test_failures_show_on_the_home_page_the_badge_and_the_lead(client, sign_in, run_jobs):
    site(alert_main_number="")
    sign_in("Staff")
    assert client.get("/admin/").context["home"]["failed_alerts"] is None
    lead = new_lead()
    run_jobs()
    response = client.get("/admin/")
    assert response.context["home"]["failed_alerts"]["title"].startswith("1 alert to the team")
    assert "ALERTS FAILED" in response.content.decode()
    page = client.get(reverse("admin:leads_lead_change", args=[lead.pk])).content.decode()
    assert "The main alert number is blank or has not been tested" in page
    listed = client.get(reverse("admin:leads_alert_changelist") + "?status__exact=failed")
    assert listed.status_code == 200
    assert "Send test alert" not in listed.content.decode()


def test_a_lead_added_by_hand_alerts(client, sign_in, run_jobs):
    site()
    sign_in("Staff", "sam@example.com")
    form = {
        "name": "Ann Lee",
        "phone": "904-555-0143",
        "source": "phone",
        "status": "new",
        "notes-TOTAL_FORMS": 0,
        "notes-INITIAL_FORMS": 0,
    }
    assert client.post(reverse("admin:leads_lead_add"), form).status_code == 302
    run_jobs()
    assert outcomes(kind="new_lead")["sam@example.com"] == ("delivered", "")


def test_a_person_asked_for_later_is_alerted_once_more(team, run_jobs):
    site()
    lead = new_lead(source="chat", complete=False)
    run_jobs()
    first = Message.objects.get(to_address="sam@example.com")
    assert first.subject.startswith("UNFINISHED CHAT: New lead: Marcus Bell")
    Lead.objects.filter(pk=lead.pk).update(wants_person=True)
    for _ in range(2):
        queue_alerts.defer(lead_id=lead.pk, news="person")
    run_jobs()
    again = Alert.objects.filter(lead=lead, kind="update", address="sam@example.com")
    assert again.count() == 1
    assert again.get().message.subject.startswith("NOW WANTS A PERSON: ")


def test_the_email_says_how_to_reach_them_and_what_they_wrote(team, run_jobs):
    site()
    new_lead(source="google_ads_form", email="dana@example.com", job_notes="Next week")
    run_jobs()
    body = Message.objects.get(to_address="sam@example.com").body
    assert "Email: dana@example.com" in body
    assert "Notes: Next week" in body
    assert "Came from: Google Ads form" in body


@pytest.mark.django_db
def test_an_account_that_is_not_on_the_team_is_told_nothing():
    User.objects.create_user(email="driver@example.com", is_staff=False)
    User.objects.create_user(email="office@example.com", is_staff=True)
    addresses = [address for _, address in alerts.recipients(SiteSettings.load())]
    assert "office@example.com" in addresses
    assert "driver@example.com" not in addresses
