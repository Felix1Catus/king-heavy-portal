"""B5 and B7: the chat service, one lead per chat, expiry and retention."""

import threading
from datetime import timedelta
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.catalog.models import Equipment, ZipCode
from apps.chat import service, tasks
from apps.chat.models import ActionRun, ChatMessage, ChatSession
from apps.consent import services as consent
from apps.consent.models import ConsentEvent, ConsentText, Suppression
from apps.contacts import services as contacts
from apps.contacts.models import Contact
from apps.core import jobs
from apps.flows.models import CHAT, Flow, FlowVersion
from apps.leads.models import Lead
from chatengine.types import Agree, Answer, Back, Confirm, Handover, Press, Restart, Skip

# Without this, the transactional tests after the first lose the seeded rows.
pytestmark = pytest.mark.django_db(serialized_rollback=True)

PHONE, EMAIL = "+19045550142", "pat@example.com"


def day(days):
    """A time the chat accepts, this many days ahead."""
    return f"{timezone.localdate() + timedelta(days=days):%Y-%m-%d}T09:00"


class Visitor:
    """Drives the service as the page will, pressing buttons by their labels."""

    def __init__(self, first="317G", **start):
        version = service.published()
        opening = service.first_screen(version)
        event = self._press(opening.view, first) if first else Handover(seq=0)
        self.turn = service.start(version.pk, event, "203.0.113.7", "Test browser", **start)
        self.token = self.turn.token

    @staticmethod
    def _press(view, label, *ticks, seq=0):
        ids = {c.label: c.id for c in view.controls}
        return Press(seq=seq, button=ids[label], chosen=tuple(ids[t] for t in ticks))

    @property
    def session(self):
        return ChatSession.objects.get(pk=self.turn.session.pk)

    @property
    def lead(self):
        return Lead.objects.get(chat_session=self.session)

    def send(self, kind, **fields):
        fields.setdefault("seq", self.session.state["seq"])
        self.turn = service.submit(self.token, kind(**fields), "203.0.113.7", "Test browser")
        return self.turn

    def press(self, label, *ticks):
        event = self._press(self.turn.view, label, *ticks, seq=self.session.state["seq"])
        self.turn = service.submit(self.token, event, "203.0.113.7", "Test browser")
        return self.turn

    def answer(self, text):
        return self.send(Answer, text=text)

    def to_name(self, *attachments):
        self.press("Continue", *attachments)
        self.press("No, machine only")
        self.press("Delivery")
        self.answer("32256")
        self.answer(day(3))
        self.answer(day(5))
        return self

    def to_summary(self, *ticked):
        self.to_name("Rock grapple")
        self.answer("Pat Example")
        self.answer("(904) 555-0142")
        self.answer(EMAIL)
        self.send(Skip)
        self.send(Agree, ticked=ticked)
        return self


def jobs_for(name="leads.queue_alerts"):
    return list(ProcrastinateJob.objects.filter(task_name=name))


def publish_wording():
    wording = ConsentText.objects.create(key="sms_quote", body="Text me about my quote.")
    consent.publish(wording, None)
    return wording


def test_the_first_event_makes_the_session_and_its_transcript():
    visitor = Visitor(page_url="https://example.com/rent", tracking={"utm_source": "a", "x": "b"})
    session = visitor.session
    assert session.token_hash != visitor.token
    assert len(session.token_hash) == 64
    assert "203.0.113.7" not in session.ip_hash
    assert (session.status, session.tracking) == ("open", {"utm_source": "a"})
    assert session.expires_at == session.last_seen_at + timedelta(hours=24)
    assert list(session.messages.values_list("n", "role", "text"))[1:] == [
        (2, "visitor", "317G"),
        (3, "bot", "Any attachments for the 317G?"),
    ]
    assert not Lead.objects.exists()  # no way to reach them yet


def test_an_unknown_or_timed_out_token_gets_nothing():
    visitor = Visitor()
    assert service.submit("nonsense", Back(seq=1), "203.0.113.7") is None
    assert service.resume("nonsense") is None
    ChatSession.objects.update(expires_at=timezone.now())
    assert visitor.send(Back) is None
    assert service.resume(visitor.token) is None


def test_a_reload_gets_the_transcript_and_the_same_screen():
    visitor = Visitor()
    turn = service.resume(visitor.token)
    assert turn.view == visitor.turn.view
    assert [m.n for m in turn.lines] == [1, 2, 3]


def test_an_old_screen_changes_nothing():
    visitor = Visitor()
    before = ChatMessage.objects.count()
    visitor.send(Press, seq=0, button="b1")
    assert ChatMessage.objects.count() == before
    assert visitor.session.state["seq"] == 1


def test_a_confirmed_request_is_one_complete_lead_with_its_consent():
    ZipCode.objects.create(zip="32205", state="FL", city="Jacksonville")  # a list without theirs
    publish_wording()
    visitor = Visitor().to_summary("sms_quote")
    assert not visitor.lead.complete
    assert jobs_for() == []  # an unfinished lead waits for the sweep

    visitor.send(Confirm)
    lead = visitor.lead
    assert (lead.source, lead.status, lead.complete) == ("chat", "new", True)
    assert (lead.name, lead.phone, lead.email) == ("Pat Example", PHONE, EMAIL)
    assert (lead.equipment.code, lead.fulfilment, lead.operator) == ("317g", "delivery", "no")
    assert [a.code for a in lead.attachments.all()] == ["grapple"]
    assert (lead.zip, lead.zip_unknown, lead.wants_person) == ("32256", True, False)
    assert lead.start_at < lead.end_at
    assert lead.completed_at
    assert lead.flow_version == visitor.session.flow_version
    assert visitor.session.status == "confirmed"

    event = ConsentEvent.objects.get()
    assert (event.address, event.box_checked, event.source) == (PHONE, True, "chat")
    assert (event.chat_session_id, event.ip) == (lead.chat_session_id, "203.0.113.7")

    [job] = jobs_for()
    assert (job.args, job.queue_name, job.lock) == (
        {"lead_id": lead.pk},
        "alerts",
        f"alerts:{lead.pk}",
    )


def test_a_tick_on_a_stopped_number_is_told_to_text_start():
    publish_wording()
    consent.withdraw(
        "sms", PHONE, Suppression.Reason.SMS_STOP, Suppression.Scope.ALL, consent.Source.SMS_REPLY
    )
    visitor = Visitor().to_summary("sms_quote")
    visitor.send(Confirm)
    assert service.STOPPED in [m.text for m in visitor.turn.lines]


def test_a_chat_left_after_the_phone_number_keeps_everything_given():
    visitor = Visitor().to_name()
    visitor.answer("Pat Example")
    visitor.answer("904-555-0142")
    lead = visitor.lead
    assert (lead.phone, lead.equipment.code, lead.zip) == (PHONE, "317g", "32256")
    assert lead.start_at
    assert lead.end_at
    assert not lead.complete


def test_start_over_and_back_never_blank_a_filled_field():
    visitor = Visitor().to_name("Rock grapple", "Digging bucket")
    visitor.answer("Pat Example")
    visitor.answer("904-555-0142")
    visitor.send(Back)
    visitor.send(Restart)
    assert (visitor.lead.name, visitor.lead.phone) == ("Pat Example", PHONE)

    visitor.press("35P")
    visitor.press("Continue", "Digging bucket")
    visitor.press("No, machine only")
    visitor.press("Delivery")
    visitor.answer("32256")
    visitor.answer(day(10))  # after the first chat's return date
    visitor.answer(day(12))
    visitor.answer("Pat Example")
    visitor.answer("904-555-0142")
    lead = visitor.lead
    assert (lead.equipment.code, [a.code for a in lead.attachments.all()]) == ("35p", ["bucket"])
    assert lead.start_at < lead.end_at
    assert Lead.objects.count() == 1


def test_talk_to_a_person_asks_for_the_number_then_alerts_at_once():
    visitor = Visitor(first=None)
    assert visitor.turn.view.kind == "phone"
    assert not Lead.objects.exists()
    visitor.answer("904-555-0142")
    lead = visitor.lead
    assert (lead.wants_person, lead.complete, lead.follow_up_at) == (True, False, None)
    assert visitor.session.status == "handed_over"
    assert len(jobs_for()) == 1


def test_a_handover_after_the_team_was_alerted_is_due_at_once():
    visitor = Visitor().to_name()
    visitor.answer("Pat Example")
    visitor.answer("904-555-0142")
    Lead.objects.update(alert_queued_at=timezone.now())
    visitor.send(Handover)
    assert visitor.lead.follow_up_at
    [job] = jobs_for()
    assert job.args == {"lead_id": visitor.lead.pk, "news": "person"}


def test_a_request_sent_after_the_partial_alert_is_told_again():
    visitor = Visitor().to_name()
    visitor.answer("Pat Example")
    visitor.answer("904-555-0142")
    Lead.objects.update(alert_queued_at=timezone.now())
    visitor.answer(EMAIL)
    visitor.send(Skip)
    visitor.send(Confirm)  # no wording is published, so there is no consent screen
    [job] = jobs_for()
    assert job.args["news"] == "complete"


def test_an_exact_phone_links_the_contact_and_a_merge_moves_the_lead():
    contact = Contact.objects.create(first_name="Pat")
    contacts.add_method(contact, "phone", PHONE)
    visitor = Visitor(first=None)
    visitor.answer("904-555-0142")
    assert visitor.lead.contact == contact

    kept = Contact.objects.create(first_name="Patricia")
    contacts.merge(kept, contact, None)
    assert visitor.lead.contact == kept


def test_a_withdrawn_machine_leaves_old_chats_too():
    visitor = Visitor()
    Equipment.objects.filter(code="35p").update(active=False)
    visitor.send(Restart)
    assert "35P" not in [c.label for c in visitor.turn.view.controls]


def test_a_chat_keeps_its_version_and_a_stale_frame_starts_on_the_new_one():
    visitor = Visitor()
    first = visitor.session.flow_version
    flow = Flow.objects.get(key=CHAT)
    graph = {**flow.draft, "steps": [dict(step) for step in flow.draft["steps"]]}
    graph["steps"][0]["text"] = "Which machine?"
    flow.published = FlowVersion.objects.create(flow=flow, number=2, graph=graph)
    flow.save()

    visitor.send(Restart)
    assert visitor.turn.view.text == first.graph["steps"][0]["text"]
    turn = service.start(first.pk, Press(seq=0, button="b1"), "203.0.113.7")
    assert (turn.view.text, turn.session.flow_version.number) == ("Which machine?", 2)
    assert turn.session.state["seq"] == 0  # the old screen's button was not applied


def test_a_lead_needs_a_phone_or_an_email():
    with pytest.raises(IntegrityError, match="lead_phone_or_email"), transaction.atomic():
        Lead.objects.create(name="Pat")
    with pytest.raises(ValidationError, match="phone number or an email"):
        Lead(name="Pat").full_clean()
    lead = Lead(phone="(904) 555-0142", source="google_ads_form")
    lead.full_clean()
    assert lead.phone == PHONE


def test_one_lead_per_session():
    visitor = Visitor(first=None)
    visitor.answer("904-555-0142")
    with pytest.raises(IntegrityError), transaction.atomic():
        Lead.objects.create(chat_session=visitor.session, phone=PHONE)


def test_the_first_contact_time_is_kept():
    lead = Lead.objects.create(phone=PHONE)
    lead.status = Lead.Status.NO_CONNECT
    lead.save()
    assert lead.first_contacted_at is None
    lead.status = Lead.Status.CONTACTED
    lead.save(update_fields=["status"])
    first = Lead.objects.get().first_contacted_at
    assert first
    lead.status = Lead.Status.CONVERTED
    lead.save()
    assert Lead.objects.get().first_contacted_at == first


def test_a_failure_leaves_no_lead_no_job_and_no_change(clean_queue):
    visitor = Visitor(first=None)
    real = jobs.defer

    def defer_then_fail(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("after the job was deferred")

    with mock.patch.object(jobs, "defer", defer_then_fail), pytest.raises(RuntimeError):
        visitor.answer("904-555-0142")
    assert not Lead.objects.exists()
    assert jobs_for() == []
    assert (visitor.session.phone, visitor.session.state["seq"]) == ("", 1)


def test_two_confirms_at_once_give_one_lead_one_run_and_one_job(clean_queue):
    flow = Flow.objects.get(key=CHAT)
    graph = {**flow.draft, "steps": [dict(step) for step in flow.draft["steps"]]}
    graph["steps"][-1]["actions"] = [{"id": "a9", "type": "notify_team"}]
    flow.published = FlowVersion.objects.create(flow=flow, number=2, graph=graph)
    flow.save()
    visitor = Visitor().to_summary()
    seq = visitor.session.state["seq"]
    together, failures = threading.Barrier(2), []

    def confirm():
        try:
            together.wait(timeout=10)
            service.submit(visitor.token, Confirm(seq=seq), "203.0.113.7")
        except Exception as error:  # noqa: BLE001  (shown by the assert below)
            failures.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=confirm) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert failures == []
    assert (Lead.objects.count(), ActionRun.objects.count(), len(jobs_for())) == (1, 1, 1)
    assert ChatMessage.objects.filter(text="Confirm").count() == 1


def test_idle_chats_expire_and_the_lead_stays(run_jobs):
    idle = Visitor(first=None)
    idle.answer("904-555-0199")
    ChatSession.objects.filter(pk=idle.session.pk).update(status="open", expires_at=timezone.now())
    live = Visitor()
    jobs.defer(tasks.expire_chats, timestamp=0)
    run_jobs()
    assert (idle.session.status, live.session.status) == ("expired", "open")
    assert Lead.objects.count() == 1


def test_old_chats_are_deleted_and_their_leads_kept(run_jobs):
    old = Visitor(first=None)
    old.answer("904-555-0199")
    lead = old.lead
    recent = Visitor()
    long_ago = timezone.now() - timedelta(days=25 * 31)
    ChatSession.objects.filter(pk=lead.chat_session_id).update(last_seen_at=long_ago)
    jobs.defer(tasks.purge, timestamp=0)
    run_jobs()
    assert list(ChatSession.objects.values_list("pk", flat=True)) == [recent.turn.session.pk]
    assert not ChatMessage.objects.filter(session_id=lead.chat_session_id).exists()
    lead.refresh_from_db()
    assert (lead.chat_session, lead.phone) == (None, "+19045550199")
    assert ProcrastinateJob.objects.filter(task_name="chat.purge", status="succeeded").exists()
