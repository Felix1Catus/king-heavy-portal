"""B3: consent, summary, handover and effects."""

from dataclasses import replace

from chatengine import engine, graph
from chatengine.types import Box, Confirm, Consent, RecordConsent, Run, SaveLead, Say
from tests.unit.chat_helpers import CAT, FLOW, NOW, Chat


def test_there_is_no_confirm_without_the_consent_screen():
    chat = Chat().to_consent()
    assert chat.view.step == "@consent"
    before = chat.state
    assert chat.confirm().state == before
    # A state that claims the summary without a consent answer is refused too.
    forced = engine.load_state({**engine.dump_state(before), "step": "@summary"})
    result = engine.handle(FLOW, forced, Confirm(seq=forced.seq), CAT, NOW)
    assert result.state == forced
    assert not result.effects


def test_boxes_are_optional_and_carry_no_tick():
    chat = Chat().to_consent()
    boxes = [c for c in chat.view.controls if c.type == "box"]
    assert [b.id for b in boxes] == ["sms_quote", "email_marketing"]
    assert all(not b.value for b in boxes)
    assert not {"checked", "required"} & set(vars(boxes[0]))
    chat.agree()
    assert chat.view.step == "@summary"


def test_the_email_box_needs_an_email():
    chat = Chat().to_consent(email=None)
    assert [c.id for c in chat.view.controls if c.type == "box"] == ["sms_quote"]
    before = chat.state
    assert chat.agree("email_marketing").state == before


def test_the_summary_says_it_is_a_quote_request():
    chat = Chat().to_consent()
    chat.agree("sms_quote")
    assert chat.view.notes[-1] == "This is a quote request, not a confirmed booking."
    assert "Machine: 317G" in chat.view.notes
    assert "Phone: (904) 555-0142" in chat.view.notes
    assert "Start: Tue, Jan 5 2027, 9:00 AM" in chat.view.notes
    assert "not a confirmed booking" in chat.said()[-1]


def test_confirm_records_consent_saves_the_lead_then_runs_the_end_actions():
    flow = graph.default_flow()
    flow["steps"][-1]["actions"] = [
        {"id": "a7", "type": "send_email", "to": {"kind": "visitor"}, "template": "3"},
        {"id": "a8", "type": "create_lead"},
    ]
    chat = Chat(graph.load_graph(flow)).to_consent()
    chat.agree("sms_quote")
    assert not chat.of(Run)
    result = chat.confirm()
    consent, lead, run, say = [e for e in result.effects if not _from_visitor(e)]
    assert consent == RecordConsent((("sms_quote", 1, True), ("email_marketing", 2, False)))
    assert (lead.trigger, lead.complete, lead.answers["phone"]) == ("confirm", True, "+19045550142")
    assert isinstance(run, Run)
    assert run.action.id == "a7"
    assert isinstance(say, Say)
    assert chat.state.done == {"a7"}
    assert chat.state.status == "confirmed"
    assert not chat.view.can_back
    assert chat.restart().state.status == "confirmed"  # a new request is a new chat


def _from_visitor(effect):
    return isinstance(effect, Say) and effect.role == "visitor"


def test_after_a_phone_every_accepted_answer_saves_the_lead():
    chat = Chat().to_name()
    chat.answer("Pat")
    assert not chat.of(SaveLead)
    chat.answer("904-555-0142")
    for step in (lambda: chat.answer("pat@example.com"), chat.skip):
        result = step()
        saves = [e for e in result.effects if isinstance(e, SaveLead)]
        assert [(s.trigger, s.complete) for s in saves] == [("contact", False)]


def test_a_quote_without_a_phone_question_asks_for_one():
    flow = graph.default_flow()
    for step in flow["steps"]:
        if step["id"] == "s8":
            step["buttons"][0]["target"] = "s14"
    chat = Chat(graph.load_graph(flow)).to_name()
    chat.answer("Pat")
    assert chat.view.step == "@phone"
    chat.answer("904-555-0142")
    assert chat.view.step == "@consent"
    assert [e.trigger for e in chat.of(SaveLead)] == ["contact"]
    chat.back()
    assert chat.view.step == "@phone"
    assert "phone" not in chat.state.answers


def test_talk_to_a_person_with_a_phone():
    chat = Chat().to_consent()
    result = chat.handover()
    saves = [e for e in result.effects if isinstance(e, SaveLead)]
    assert [(s.trigger, s.complete) for s in saves] == [("handover", False)]
    assert chat.view.step == "@handed_over"
    assert chat.state.status == "handed_over"
    assert "(904) 555-0100" in chat.said()[-1]
    before = chat.state
    assert chat.handover().state == before


def test_talk_to_a_person_without_a_phone_saves_only_once_one_is_given():
    chat = Chat()
    chat.press("317G")
    chat.handover()
    assert chat.view.step == "@phone"
    assert "Or call us at (904) 555-0100." in chat.view.notes
    assert not chat.of(SaveLead)
    chat.back()
    assert chat.view.step == "s2"
    assert "handover_pending" not in chat.state.flags
    chat.handover()
    result = chat.answer("904-555-0142")
    assert [e.trigger for e in result.effects if isinstance(e, SaveLead)] == ["handover"]
    assert chat.view.step == "@handed_over"


def test_talk_to_a_person_on_the_quote_phone_screen():
    flow = graph.default_flow()
    flow["start"] = "s14"
    chat = Chat(graph.load_graph(flow))
    assert chat.view.step == "@phone"
    chat.handover()
    chat.answer("904-555-0142")
    assert chat.view.step == "@handed_over"


def test_talk_to_a_person_after_a_closed_chat_and_back():
    flow = graph.default_flow()
    flow["start"] = "s22"
    chat = Chat(graph.load_graph(flow))
    text = chat.view.text
    assert chat.view.step == "@closed"
    chat.handover()
    chat.back()
    assert (chat.view.step, chat.view.text) == ("@closed", text)


def test_back_clears_consent():
    chat = Chat().to_consent()
    chat.agree("sms_quote")
    chat.back()
    assert chat.view.step == "@consent"
    assert chat.state.consent is None


def test_an_action_runs_once_even_after_back_and_start_over():
    flow = graph.default_flow()
    flow["steps"][0]["buttons"][0]["actions"] = [{"id": "a7", "type": "notify_team"}]
    chat = Chat(graph.load_graph(flow))
    chat.press("317G")
    chat.back()
    chat.press("317G")
    chat.restart()
    chat.press("317G")
    assert len(chat.of(Run)) == 1


def test_with_no_wording_published_there_is_no_consent_screen():
    chat = Chat(cat=replace(CAT, consent=Consent(()))).to_consent()
    assert chat.view.step == "@summary"
    assert "These boxes are optional." not in chat.said()
    chat.back()
    assert chat.view.step == "s13"
    chat.skip()
    result = chat.confirm()
    assert chat.state.status == "confirmed"
    assert RecordConsent(()) in result.effects


def test_wording_published_while_on_screen_is_shown_again():
    chat = Chat().to_consent()
    chat.cat = replace(CAT, consent=Consent((Box("sms_quote", 7, "New words."),)))
    chat.agree("sms_quote")
    assert chat.view.step == "@consent"
    assert [c.label for c in chat.view.controls if c.type == "box"] == ["New words."]
    chat.agree("sms_quote")
    chat.confirm()
    assert chat.of(RecordConsent) == [RecordConsent((("sms_quote", 7, True),))]
