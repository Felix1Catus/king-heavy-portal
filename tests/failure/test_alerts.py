"""B13: a lead is never lost and a failed alert always shows."""

import contextlib
import signal
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import time_machine
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import AlreadyEnqueued

from apps.accounts.models import User
from apps.core import jobs
from apps.core.tasks import rescue_stalled
from apps.leads.models import Alert, Lead
from apps.messaging.models import FakeCall, Message, Template
from tests.db.alert_helpers import MAIN, new_lead, outcomes, run_retries, site

from .test_worker import start_worker, wait_until  # noqa: F401

pytestmark = pytest.mark.failure


@pytest.fixture
def team(make_user):
    for name in ("sam", "ann"):
        make_user("Staff", f"{name}@example.com")


def test_a_worker_killed_just_after_a_send_still_delivers(
    team,
    start_worker,  # noqa: F811
    run_jobs,
    settings,
):
    site(alert_main_number="")
    new_lead()
    worker = start_worker("--queues=alerts", FAKE_HANG="after_accept")
    wait_until(lambda: FakeCall.objects.exists(), worker)
    worker.send_signal(signal.SIGKILL)
    worker.wait(timeout=10)
    assert Message.objects.filter(status="sending").count() == 1

    settings.STALLED_SECONDS = 2
    time.sleep(2.5)
    with contextlib.suppress(AlreadyEnqueued):
        jobs.defer(rescue_stalled, timestamp=0)
    run_jobs()
    assert set(Alert.objects.filter(channel="email").values_list("status", flat=True)) == {
        "delivered"
    }
    assert FakeCall.objects.count() == 3  # the one in hand went twice: better than not at all


def test_the_email_provider_off_keeps_the_lead_and_fails_at_once(team, run_jobs, settings):
    site()
    settings.PROVIDER_EMAIL = "live"  # no Postmark key is saved
    lead = new_lead()
    run_jobs()
    assert Lead.objects.filter(pk=lead.pk).exists()
    got = outcomes(lead=lead)
    assert got["sam@example.com"] == ("failed", "not_configured")
    assert got[MAIN] == ("delivered", "")


def test_an_undelivered_report_fails_the_alert(team, run_jobs):
    site(alert_main_number="+19045550105")
    lead = new_lead()
    run_jobs()
    assert outcomes(lead=lead, channel="sms") == {"+19045550105": ("failed", "undelivered")}


def test_the_night_and_the_tenth_lead_still_text(team, run_jobs):
    site()
    night = datetime(2026, 12, 28, 1, 0, tzinfo=ZoneInfo("America/New_York"))
    with time_machine.travel(night, tick=False):
        for number in range(10):
            new_lead(phone=f"+1904555015{number}")
        run_jobs()
    texts = Alert.objects.filter(channel="sms")
    assert list(texts.values_list("status", flat=True)) == ["delivered"] * 10


def test_no_text_template_and_one_bad_address_stop_nothing_else(team, run_jobs):
    site()
    Template.objects.filter(system_key="lead_alert_sms").delete()
    User.objects.filter(email="ann@example.com").update(email="not an address")
    lead = new_lead()
    run_jobs()
    got = outcomes(lead=lead)
    assert got["not an address"] == ("failed", "bad_address")
    assert got["sam@example.com"] == ("delivered", "")
    assert got[MAIN] == ("delivered", "")
    assert Message.objects.get(to_address=MAIN).body.startswith("New lead: Marcus Bell")


def test_an_address_that_cannot_be_rendered_does_not_stop_the_others(team, run_jobs, monkeypatch):
    from apps.leads import alerts

    real = alerts._wording

    def broken(channel, values):
        if channel == "sms":
            raise RuntimeError("no")
        return real(channel, values)

    monkeypatch.setattr(alerts, "_wording", broken)
    site()
    lead = new_lead()
    run_jobs()
    assert outcomes(lead=lead)[MAIN] == ("failed", "RuntimeError")
    assert outcomes(lead=lead)["sam@example.com"] == ("delivered", "")


def test_an_alert_with_no_answer_stops_after_five_tries(team, run_jobs):
    site(alert_extra_emails=["unknown@example.com"])
    lead = new_lead()
    run_retries(run_jobs)
    assert outcomes(lead=lead)["unknown@example.com"] == ("failed", "timeout")
    assert Message.objects.get(to_address="unknown@example.com").attempts == 5
    assert Alert.recent_failures().exists()
    assert not ProcrastinateJob.objects.filter(status="todo").exists()
