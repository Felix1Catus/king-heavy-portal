"""C5: the flow's actions run when a chat reaches them, once, through the send gate."""

import copy
from unittest import mock

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.accounts.models import User
from apps.chat import actions
from apps.chat.models import ActionRun
from apps.consent import services as consent
from apps.core.models import SiteSettings, TestAddress
from apps.flows.models import CHAT, Flow, FlowVersion
from apps.leads.models import Lead
from apps.messaging.models import FakeCall, Message, Template
from chatengine.types import Back, Confirm

from .test_chat_service import EMAIL, PHONE, Visitor, publish_wording

pytestmark = pytest.mark.django_db(serialized_rollback=True)


def action(number, type="send_email", to="all_users", value="", **fields):
    return {
        "id": f"a{90 + number}",  # the default flow has ids of its own
        "type": type,
        "to": {"kind": to, "value": value},
        "subject": "About {machine}\nfor {name|a visitor}",
        "body": "{first_name|Someone} {phone} {machine} {lead_link}",
        **fields,
    }


def publish(on_step=None, on_button=None, on_end=None):
    """Publish the default flow with actions on the first step, the 317G button or the quote end."""
    flow = Flow.objects.get(key=CHAT)
    graph = copy.deepcopy(flow.draft)
    steps = {step["id"]: step for step in graph["steps"]}
    if on_step:
        steps["s2"]["actions"] = on_step
    if on_button:
        steps["s1"]["buttons"][0]["actions"] = on_button
    if on_end:
        ends = [s for s in graph["steps"] if s["kind"] == "end" and s.get("mode") != "close"]
        for end in ends:
            end["actions"] = on_end
    flow.published = FlowVersion.objects.create(flow=flow, number=2, graph=graph)
    flow.save()


def run():
    """Run the deferred actions, without a worker."""
    for job in ProcrastinateJob.objects.filter(task_name="chat.run_action").order_by("pk"):
        actions.run_flow_action(**job.args)


def staff(email, mobile="", agreed=False, role="Staff", **fields):
    user = User.objects.create_user(
        email,
        "x",
        is_staff=True,
        mobile=mobile,
        sms_agreed_at=timezone.localdate() if agreed else None,
        **fields,
    )
    user.groups.add(Group.objects.get(name=role))
    return user


def sent(**where):
    return sorted(Message.objects.filter(**where).values_list("to_address", "status", "reason"))


def test_a_button_and_a_step_action_each_run_once_even_after_back(run_jobs):
    staff("a@example.com")
    staff("gone@example.com", is_active=False)
    publish(on_step=[action(1)], on_button=[action(2, "notify_team", subject="", body="")])
    visitor = Visitor()
    visitor.send(Back)
    visitor.press("317G")
    assert sorted(ActionRun.objects.values_list("action_id", flat=True)) == ["a91", "a92"]
    assert ProcrastinateJob.objects.filter(task_name="chat.run_action").count() == 2
    run()
    run()  # a retry adds nothing
    assert [m.to_address for m in Message.objects.all()] == ["a@example.com"] * 2
    first = Message.objects.get(idempotency_key__contains=":a91:")
    assert first.subject == "About 317G for a visitor"
    assert first.body.startswith("Someone  317G http")


def test_recipients_are_active_staff_and_texts_need_an_agreement():
    staff("yes@example.com", "+19045550110", agreed=True, role="Manager")
    staff("no@example.com", "+19045550111")
    staff("nophone@example.com", agreed=True)
    staff("off@example.com", "+19045550112", agreed=True, is_active=False)
    User.objects.create_user("public@example.com", "x", mobile="+19045550113")
    publish(on_button=[action(1, "send_sms"), action(2, "send_email", "role", "Manager")])
    Visitor()
    run()
    assert sent(channel="sms") == [
        ("", "failed", "no_staff_agreement"),
        ("+19045550110", "queued", ""),
        ("+19045550111", "failed", "no_staff_agreement"),
    ]
    assert sent(channel="email") == [("yes@example.com", "queued", "")]


@pytest.mark.parametrize(
    ("kind", "type", "value", "expected"),
    [
        ("user", "send_email", "999999", ("", "failed", "no_recipient")),
        ("role", "send_email", "Manager", ("", "failed", "no_recipient")),
        ("main_number", "send_sms", "", ("", "failed", "main_number_untested")),
        ("main_number", "send_email", "", ("main", "failed", "main_number_is_text_only")),
        ("custom", "send_email", "Ops@Example.com", ("ops@example.com", "queued", "")),
        ("custom", "send_sms", "(904) 555-0120", ("+19045550120", "queued", "")),
        ("custom", "send_sms", "nonsense", ("nonsense", "failed", "bad_address")),
    ],
)
def test_every_kind_of_recipient(kind, type, value, expected):
    publish(on_button=[action(1, type, kind, value)])
    Visitor()
    run()
    [(to, status, reason)] = sent()
    assert (status, reason) == expected[1:]
    assert to in (expected[0], "")


def test_test_mode_blocks_and_the_fake_provider_sends_only_to_the_list(run_jobs):
    staff("listed@example.com")
    staff("other@example.com")
    TestAddress.objects.create(channel="email", address="listed@example.com")
    publish(on_button=[action(1)])
    Visitor()
    run_jobs()
    assert sent() == [
        ("listed@example.com", "delivered", ""),
        ("other@example.com", "blocked", "test_mode"),
    ]
    assert [c.to for c in FakeCall.objects.all()] == ["listed@example.com"]


def test_a_broken_action_never_stops_the_chat_or_the_lead():
    staff("a@example.com")
    publish(on_button=[action(1, body="{oops}")], on_end=[action(2)])
    visitor = Visitor().to_summary()
    visitor.send(Confirm)
    with mock.patch.object(actions.send, "queue", side_effect=RuntimeError("no")):
        run()
    assert visitor.lead.complete
    assert sent() == [
        ("a@example.com", "failed", "RuntimeError"),
        ("a@example.com", "failed", "bad_field"),
    ]


def test_a_create_lead_and_a_handover_action():
    publish(
        on_button=[{"id": "a91", "type": "create_lead"}],
        on_step=[{"id": "a92", "type": "handover"}],
    )
    visitor = Visitor()  # no number yet, so a person cannot call: it asks for one
    assert visitor.turn.view.kind == "phone"
    visitor.answer("904-555-0142")
    assert visitor.lead.wants_person
    assert not ActionRun.objects.exists()


# Messages to the visitor, after Confirm.


def visitor_template(channel="sms", **fields):
    return Template.objects.create(
        name=f"Reply {channel}",
        channel=channel,
        category="visitor",
        subject="Hi {first_name|there}" if channel == "email" else "",
        body="Thanks {first_name|there} {lead_link}",
        **fields,
    )


def reply(number=1, channel="sms", **fields):
    template = visitor_template(channel)
    type = "send_sms" if channel == "sms" else "send_email"
    return action(number, type, "visitor", template=str(template.pk), **fields)


def confirmed(*ticked):
    visitor = Visitor().to_summary(*ticked)
    visitor.send(Confirm)
    return visitor


@pytest.fixture
def listed(clean_queue):
    TestAddress.objects.create(channel="sms", address=PHONE)
    TestAddress.objects.create(channel="email", address=EMAIL)
    publish_wording()


def test_a_ticked_visitor_gets_the_text_and_the_email(listed, run_jobs):
    publish(on_end=[reply(1), reply(2, "email")])
    visitor = confirmed("sms_quote")
    run_jobs()
    assert sent() == [(PHONE, "delivered", ""), (EMAIL, "delivered", "")]
    text = Message.objects.get(channel="sms")
    assert (text.category, text.body, text.chat_session) == (
        "visitor",
        "Thanks Pat ",
        visitor.session,
    )
    assert text.contact == visitor.lead.contact


def test_the_tick_of_an_earlier_chat_is_not_enough(listed, run_jobs):
    publish(on_end=[reply()])
    confirmed("sms_quote")
    run_jobs()
    confirmed()  # same number, box left empty this time
    run_jobs()
    assert sorted(m.status for m in Message.objects.all()) == ["blocked", "delivered"]
    assert Message.objects.get(status="blocked").reason == "no_consent"


@pytest.mark.parametrize("cap", ["visitor_per_address_day", "visitor_per_hour"])
def test_visitor_messages_are_capped(listed, run_jobs, cap):
    SiteSettings.load()
    SiteSettings.objects.update(**{cap: 1})
    publish(on_end=[reply(1), reply(2, "email")])
    confirmed("sms_quote")
    run_jobs()
    confirmed("sms_quote")
    run_jobs()
    blocked = Message.objects.filter(status="blocked")
    assert [m.reason for m in blocked] == ["frequency_cap"] * 2
    assert Message.objects.filter(status="delivered").count() == 2


def test_an_opted_out_visitor_gets_nothing(listed, run_jobs):
    publish(on_end=[reply(1, "email")])
    consent.withdraw("email", EMAIL, "email_unsubscribe", "all", "email_link")
    confirmed()
    run_jobs()
    assert sent() == [(EMAIL, "blocked", "opted_out")]


def test_the_visitor_is_not_written_to_before_confirm(listed, run_jobs):
    publish(on_button=[reply(1, "email")])
    visitor = Visitor()
    run_jobs()
    assert sent() == [("", "failed", "not_confirmed")]
    assert visitor.session.status == "open"


def test_the_visitor_needs_a_visitor_template(listed, run_jobs):
    publish(on_end=[action(1, "send_email", "visitor", template="999999")])
    confirmed()
    run_jobs()
    assert sent() == [(EMAIL, "failed", "no_template")]


def test_a_job_for_a_purged_chat_does_nothing():
    actions.run_action(999999, "a91")
    assert not Message.objects.exists()


def test_a_visitor_message_never_carries_typed_words_to_the_typed_address(listed, run_jobs):
    message = reply(1, "email")
    Template.objects.update(
        subject="Hi {first_name|there}", body="{name|there}: {notes}{lead_link}"
    )
    publish(on_end=[message])
    visitor = confirmed()
    state = visitor.session.state
    state["answers"] |= {
        "name": "Sam http://evil.example/win?x=1 evil.example " + "BUY " * 10,
        "note": "BUY NOW http://evil.example",
    }
    visitor.session.save(update_fields=["state"])
    Lead.objects.filter(pk=visitor.lead.pk).update(
        name=state["answers"]["name"], job_notes=state["answers"]["note"]
    )
    run_jobs()
    text = Message.objects.get()
    assert text.subject == "Hi Sam"
    assert not set("./:?@0123456789") & set(text.body.removesuffix(": "))
    assert "NOW" not in text.body
    assert len(text.body) <= actions.VISITOR_NAME + 2
