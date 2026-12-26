"""B2: walking and validation."""

import random
from datetime import datetime, time

import pytest

from chatengine import engine, graph
from chatengine.types import (
    Agree,
    Answer,
    Back,
    Confirm,
    Handover,
    Press,
    Restart,
    Run,
    SaveLead,
    Skip,
)
from tests.unit.chat_helpers import CAT, FLOW, NOW, TZ, Chat


def test_every_step_of_the_default_flow_can_be_shown_and_every_button_leads_on():
    """Each button of each step, from a chat placed on that step."""
    for step in FLOW.steps.values():
        if step.kind not in ("menu", "question"):
            continue
        for button in step.buttons:
            if step.select == "many" and button.value:
                continue
            chat = Chat()
            chat.state = engine.load_state(
                {
                    **engine.dump_state(chat.state),
                    "step": step.id,
                    "answers": {"phone": "+19045550142", "start_at": "2027-01-05T09:00:00-05:00"},
                }
            )
            chat.view = engine.view(FLOW, chat.state, CAT)
            if step.kind == "question":
                values = {
                    "zip": "32256",
                    "start_at": "2027-01-05T09:00",
                    "return_at": "2027-01-07T09:00",
                    "name": "Pat",
                    "phone": "904-555-0142",
                    "email": "pat@example.com",
                    "note": "Hello",
                }
                chat.answer(values[step.save_as])
            else:
                chat.send(Press, button=button.id)
            assert chat.result.errors == {}, (step.id, button.id)
            assert chat.state.seq == 1, (step.id, button.id)
            assert chat.view.step != step.id


def test_one_path_from_start_to_done():
    chat = Chat()
    chat.press("317G")
    chat.press("Continue", "Rock grapple", "Pallet forks")
    assert chat.state.answers["attachments"] == ["grapple", "forks"]
    chat.press("Yes, with operator")
    chat.press("I will pick it up")
    for text in ("32256-1234", "2027-01-05T09:00", "2027-01-06T09:00", "  Pat   Example "):
        chat.answer(text)
    chat.answer("(904) 555-0142")
    chat.answer(" Pat@Example.com ")
    chat.answer("Back gate")
    chat.agree("sms_quote")
    chat.confirm()
    assert chat.view.step == "@done"
    assert chat.state.status == "confirmed"
    assert chat.state.answers == {
        "machine": "317g",
        "attachments": ["grapple", "forks"],
        "operator": "yes",
        "delivery": "pickup",
        "zip": "32256",
        "start_at": "2027-01-05T09:00:00-05:00",
        "return_at": "2027-01-06T09:00:00-05:00",
        "name": "Pat Example",
        "phone": "+19045550142",
        "email": "pat@example.com",
        "note": "Back gate",
    }


@pytest.mark.parametrize(
    "text",
    [
        "",
        "555",
        "not a number",
        "+44 20 7946 0958",
        "1" * 5000,
        "904-555-0142 ext 5",
        "416-555-0142",
    ],
)
def test_a_bad_phone_is_refused_and_kept(text):
    chat = Chat().to_name()
    chat.answer("Pat")
    before = chat.state
    result = chat.answer(text)
    assert "phone" in result.errors
    assert chat.state == before
    assert not result.effects
    assert chat.view.controls[0].value == text[:2000]


@pytest.mark.parametrize("text", ["3225", "322567", "ABCDE", "32256-12"])
def test_a_bad_zip_is_refused(text):
    chat = Chat().to_zip()
    assert "zip" in chat.answer(text).errors


def test_an_unknown_zip_is_accepted_and_flagged():
    chat = Chat().to_zip()
    chat.answer("90210")
    assert chat.state.answers["zip"] == "90210"
    assert "zip_unknown" in chat.state.flags
    chat.back()
    assert "zip_unknown" not in chat.state.flags


@pytest.mark.parametrize(
    "text",
    [
        "tomorrow",
        "2027-02-30T09:00",
        "2027-01-04T09:59",  # past
        "2028-02-01T09:00",  # over a year ahead
        "2027-01-05T06:59",
        "2027-01-05T02:01",
        "9999-12-31T23:00",
    ],
)
def test_a_bad_start_is_refused(text):
    chat = Chat().to_zip()
    chat.answer("32256")
    assert "start_at" in chat.answer(text).errors


@pytest.mark.parametrize("text", ["2027-01-05T07:00", "2027-01-05T02:00", "2027-01-05T23:30"])
def test_hours_wrap_past_midnight(text):
    chat = Chat().to_zip()
    chat.answer("32256")
    assert not chat.answer(text).errors


def test_hours_come_from_the_catalog():
    cat = type(CAT)(**{**CAT.__dict__, "business_open": time(9), "business_close": time(17)})
    chat = Chat(cat=cat).to_zip()
    chat.answer("32256")
    assert "start_at" in chat.answer("2027-01-05T18:00").errors


def test_a_rental_is_at_least_a_day():
    chat = Chat().to_zip()
    chat.answer("32256")
    chat.answer("2027-01-05T09:00")
    assert "return_at" in chat.answer("2027-01-06T08:59").errors
    assert not chat.answer("2027-01-06T09:00").errors


def test_the_same_time_next_day_counts_when_the_clocks_go_forward():
    chat = Chat().to_zip()
    chat.answer("32256")
    chat.answer("2027-03-13T09:00")
    assert not chat.answer("2027-03-14T09:00").errors


@pytest.mark.parametrize("text", ["2027-01-04T09:00", "2029-06-01T09:00", "9999-12-31T23:00"])
def test_a_bad_return_is_refused(text):
    chat = Chat().to_zip()
    chat.answer("32256")
    chat.answer("2027-01-05T09:00")
    assert "return_at" in chat.answer(text).errors


def test_a_changed_start_drops_a_return_that_no_longer_fits():
    chat = Chat().to_name()
    state = engine.dump_state(chat.state)
    state["step"] = "s6"
    chat.state = engine.load_state(state)
    chat.answer("2027-01-06T09:00")
    assert "return_at" not in chat.state.answers


def test_name_and_note_lengths():
    chat = Chat().to_name()
    assert "name" in chat.answer("x" * 81).errors
    chat.answer("x" * 80)
    chat.answer("904-555-0142")
    chat.skip()
    assert "note" in chat.answer("x" * 1001).errors
    assert not chat.answer("a\x00b\ud800\nc").errors
    assert chat.state.answers["note"] == "ab\nc"


def test_stale_and_foreign_input_changes_nothing():
    chat = Chat()
    first = chat.state
    chat.press("317G")
    now_at = chat.state
    for event in (
        Press(button="b1", seq=first.seq),  # a double tap or a second tab
        Press(button="b1", seq=now_at.seq),  # not on this screen
        Press(button="b9", chosen=("b99",), seq=now_at.seq),
        Press(button="b9", chosen=("b9",), seq=now_at.seq),
        Press(button="b5", seq=now_at.seq),  # a tick box is not a button
        Answer(text="hello", seq=now_at.seq),
        Skip(seq=now_at.seq),
        Agree(seq=now_at.seq),
        Confirm(seq=now_at.seq),
        object(),
    ):
        result = engine.handle(FLOW, now_at, event, CAT, NOW)
        assert result.state == now_at, event
        assert not result.effects


def test_back_restores_the_answers_and_the_screen():
    chat = Chat()
    assert not chat.view.can_back
    chat.press("317G")
    chat.press("Continue", "Rock grapple")
    assert chat.view.can_back
    chat.back()
    assert chat.view.step == "s2"
    assert chat.state.answers == {"machine": "317g"}
    chat.back()
    assert chat.view.step == "s1"
    assert chat.state.answers == {}
    assert not chat.view.can_back


def test_start_over_empties_the_answers():
    chat = Chat().to_name()
    seq = chat.state.seq
    chat.restart()
    assert (chat.view.step, chat.state.answers, chat.state.trail) == ("s1", {}, ())
    assert chat.state.seq == seq + 1


def test_the_35p_never_keeps_a_loader_attachment():
    chat = Chat()
    chat.press("317G")
    chat.press("Continue", "Rock grapple", "Digging bucket")
    state = engine.dump_state(chat.state)
    state["step"] = "s1"
    chat.state = engine.load_state(state)
    chat.view = engine.view(FLOW, chat.state, CAT)
    chat.press("35P")
    assert chat.state.answers["attachments"] == ["bucket"]


def test_withdrawn_equipment_disappears_from_open_chats():
    cat = type(CAT)(**{**CAT.__dict__, "machines": {"317g": "317G"}, "attachments": {}})
    chat = Chat(cat=cat)
    assert chat.labels() == ["317G", "Other"]
    chat.press("317G")
    assert chat.labels() == ["Continue"]


def test_without_a_machine_only_what_every_machine_takes_is_offered():
    assert engine.offered(CAT, None) == {"hammer", "bucket"}


def test_conditions_and_message_steps():
    def step(sid, kind, buttons, **extra):
        return {"id": sid, "kind": kind, "x": 0, "y": 0, "text": sid, "buttons": buttons, **extra}

    def button(bid, target, **extra):
        return {"id": bid, "label": bid, "target": target, **extra}

    test = {"var": "machine", "op": "is", "value": "35p"}
    flow = graph.load_graph(
        {
            "schema": 1,
            "start": "s1",
            "next": 20,
            "steps": [
                step(
                    "s1",
                    "menu",
                    [button("b1", "s2", value="35p"), button("b2", "s2", value="317g")],
                    save_as="machine",
                ),
                step(
                    "s2",
                    "condition",
                    [button("b3", "s3", value="yes"), button("b4", "s4", value="no")],
                    test=test,
                ),
                step("s3", "message", [button("b5", "s4")]),
                step("s4", "end", [], mode="close"),
            ],
        }
    )
    small = Chat(flow)
    small.press("b1")
    assert small.said()[1:] == ["s3", "s4\nOr call us at (904) 555-0100."]
    other = Chat(flow)
    other.press("b2")
    assert other.view.step == "@closed"
    assert other.state.status == "closed"
    assert not other.of(SaveLead)


def test_a_loop_goes_to_a_person():
    flow = graph.load_graph(
        {
            "schema": 1,
            "start": "s1",
            "next": 3,
            "steps": [
                {
                    "id": "s1",
                    "kind": "message",
                    "x": 0,
                    "y": 0,
                    "text": "Round",
                    "buttons": [{"id": "b2", "label": "Next", "target": "s1"}],
                }
            ],
        }
    )
    chat = Chat(flow)
    assert chat.view.step == "@phone"
    assert len(chat.said()) == engine.MAX_HOPS + 1


@pytest.mark.parametrize("seed", range(20))
def test_random_events_keep_the_rules(seed):
    """Never an unfit attachment, a confirm without the consent screen, or a repeated action."""
    rng = random.Random(seed)  # noqa: S311
    flow = graph.default_flow()
    flow["steps"][0]["actions"] = [{"id": "a50", "type": "notify_team"}]
    flow["steps"][-1]["actions"] = [{"id": "a51", "type": "send_email"}]
    flow = graph.load_graph(flow)
    chat = Chat(flow)
    texts = [
        "32256",
        "904-555-0142",
        "pat@example.com",
        "Pat",
        "2027-01-05T09:00",
        "2027-01-08T09:00",
        "nonsense",
    ]
    consented = False
    for _ in range(600):
        ids = [c.id for c in chat.view.controls if c.id.startswith("b")] + ["b5", "b6", "b77"]
        kind = rng.choice([Press] * 8 + [Answer] * 10 + [Skip, Agree, Confirm, Back] * 2)
        if rng.random() < 0.03:
            kind = rng.choice([Restart, Handover])
        fields = {}
        if kind is Press:
            fields = {
                "button": rng.choice(ids),
                "chosen": tuple(rng.sample(ids, rng.randint(0, 2))),
            }
        elif kind is Answer:
            fields = {"text": rng.choice(texts)}
        before = chat.state
        result = chat.send(kind, **fields)
        state = result.state
        if kind is Agree and state != before:
            consented = True
        if kind in (Back, Restart) and state != before:
            consented = False
        if state.status == "confirmed" and before.status == "open":
            assert consented
            assert before.step == "@summary"
        takes = engine.offered(CAT, state.answers.get("machine"))
        assert set(state.answers.get("attachments", [])) <= takes
        if state.status in ("confirmed", "handed_over"):
            chat = Chat(flow)
            consented = False
            continue
        runs = [e.action.id for e in chat.of(Run)]
        assert len(runs) == len(set(runs))


def test_state_survives_a_round_trip():
    chat = Chat().to_consent()
    chat.agree("sms_quote")
    assert engine.load_state(engine.dump_state(chat.state)) == chat.state


def test_a_stored_state_from_version_1_still_loads():
    stored = {
        "v": 1,
        "step": "s5",
        "seq": 4,
        "answers": {"machine": "317g"},
        "trail": [["s1", {}]],
        "done": [],
        "consent": None,
        "flags": [],
        "resume": None,
        "status": "open",
    }
    state = engine.load_state(stored)
    result = engine.handle(FLOW, state, Answer(text="32256", seq=4), CAT, datetime.now(TZ))
    assert result.view.step == "s6"
