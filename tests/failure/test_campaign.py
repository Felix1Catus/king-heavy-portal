"""D10: a real worker killed in the middle of a campaign sends nothing twice."""

import contextlib
import signal
import time

import pytest
from django.contrib.auth.models import Group
from procrastinate.exceptions import AlreadyEnqueued

from apps.accounts.models import User
from apps.consent.models import ConsentState
from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core import jobs
from apps.core.models import SiteSettings
from apps.core.tasks import rescue_stalled
from apps.messaging import campaigns, marketing
from apps.messaging.models import Campaign, FakeCall, Message

from .test_worker import start_worker, wait_until  # noqa: F401  (a fixture)

pytestmark = pytest.mark.failure

PHONES = [f"+190455501{n:02d}" for n in (10, 11, 12)]


@pytest.fixture
def booked(clean_queue, monkeypatch):
    """A campaign of three, queued. The hours are not this test's subject, and the clock here
    and in the worker is the real one, so both take every hour as allowed."""
    monkeypatch.setattr(marketing, "next_allowed", lambda channel, address, site, now: now)
    site = SiteSettings.load()
    site.test_mode, site.marketing_sms_enabled = False, True
    site.twilio_service_marketing = "MG-test"
    site.save()
    for number in PHONES:
        contact = Contact.objects.create()
        add_method(contact, "phone", number)
        ConsentState.objects.create(
            channel="sms", address=number, purpose="marketing", status="confirmed"
        )
    user = User.objects.create_user("manager@example.com", "x" * 20, is_staff=True)
    user.groups.add(Group.objects.get(name="Manager"))
    row = Campaign.objects.create(
        name="Kill", channel="sms", body="Sale.", audience={"everyone": True}
    )
    campaigns.schedule(row, user, approved=True)
    campaigns.start(row.pk)
    return row


@pytest.mark.parametrize("moment", ["before_accept", "after_accept"])
def test_a_killed_campaign_sends_nothing_twice(
    booked,
    start_worker,  # noqa: F811
    run_jobs,
    settings,
    moment,
):
    worker = start_worker(
        "--queues=bulk", "--concurrency=1", FAKE_HANG=moment, OFFER_HOURS_OPEN="1"
    )
    wait_until(lambda: Message.objects.filter(status="sending").exists(), worker)
    if moment == "after_accept":
        wait_until(lambda: FakeCall.objects.exists(), worker)
    worker.send_signal(signal.SIGKILL)
    worker.wait(timeout=10)

    settings.STALLED_SECONDS = 2
    time.sleep(2.5)
    with contextlib.suppress(AlreadyEnqueued):
        jobs.defer(rescue_stalled, timestamp=0)
    run_jobs()
    campaigns.pump_all()
    run_jobs()
    campaigns.pump_all()

    calls = list(FakeCall.objects.values_list("to", flat=True))
    assert len(calls) == len(set(calls))  # at most one for each person
    assert len(calls) == (3 if moment == "after_accept" else 2)
    booked.refresh_from_db()
    assert booked.status == "done"
    found = sorted(booked.recipients.values_list("status", flat=True))
    assert found == ["delivered", "delivered", "unknown"]
