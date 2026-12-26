"""C1: the publish rules (chat.md section 8), one small flow per rule."""

from dataclasses import replace

import pytest

from apps.messaging import render, segments
from chatengine import check as rules
from chatengine import engine, graph
from chatengine.check import Team, Template, check
from tests.unit.chat_helpers import CAT, FLOW, NOW

TEAM = Team(
    users=frozenset({"1", "2"}),
    roles={"Admin": 1, "Manager": 1, "Staff": 0},
    main_number="+19045550101",
    templates={"7": Template("email"), "8": Template("sms", "x" * 161)},
)


def button(bid, target, label="Next", **more):
    return {"id": bid, "label": label, "target": target, **more}


def step(sid, kind, text, *buttons, **more):
    return {"id": sid, "kind": kind, "x": 0, "y": 0, "text": text, "buttons": list(buttons), **more}


def flow(*changed, drop=()):
    """A small sound flow (machine, attachments, dates, name, phone, quote), with changes."""
    steps = [
        step(
            "s1",
            "menu",
            "Which machine do you want?",
            button("b1", "s2", "317G", value="317g"),
            button("b2", "s2", "35P", value="35p"),
            save_as="machine",
        ),
        step(
            "s2",
            "menu",
            "Any attachments?",
            button("b3", None, "Hammer", value="hammer"),
            button("b4", "s3", "Continue"),
            save_as="attachments",
            select="many",
        ),
        step("s3", "question", "Job ZIP?", button("b5", "s4"), save_as="zip"),
        step("s4", "question", "Start when?", button("b6", "s5"), save_as="start_at"),
        step("s5", "question", "Return when?", button("b7", "s6"), save_as="return_at"),
        step("s6", "question", "Your name?", button("b8", "s7"), save_as="name"),
        step("s7", "question", "Your phone?", button("b9", "s9"), save_as="phone"),
        step("s9", "end", "Quote request", mode="quote", done_text="Thanks."),
    ]
    by_id = {s["id"]: s for s in steps} | {s["id"]: s for s in changed}
    return {
        "schema": 1,
        "start": "s1",
        "next": 100,
        "steps": [s for sid, s in by_id.items() if sid not in drop],
    }


def found(data, level="error", cat=CAT, team=TEAM):
    return {i.code: i for i in check(data, cat, team) if i.level == level}


def errors(data, **more):
    return set(found(data, "error", **more))


def warnings(data, **more):
    return set(found(data, "warning", **more))


def quote_with(action):
    return flow(step("s9", "end", "Quote request", mode="quote", actions=[{"id": "a1", **action}]))


def email(**more):
    return {
        "type": "send_email",
        "to": {"kind": "all_users"},
        "subject": "New request from {name}",
        "body": "Call {phone|them}.",
    } | more


def test_the_default_flow_has_no_errors():
    assert check(FLOW, CAT, TEAM) == []
    assert check(graph.default_flow(), CAT, TEAM) == []


def test_the_small_flow_is_sound():
    assert check(flow(), CAT, TEAM) == []
    assert check(quote_with(email()), CAT, TEAM) == []


# Rule 1: format.


@pytest.mark.parametrize(
    "data",
    [
        {"schema": 1},
        flow() | {"start": "s50"},
        flow(step("s3", "question", "Job ZIP?", button("b4", "s4"), save_as="zip")),
        flow(step("s3", "question", "Job ZIP?", save_as="zip")),
        flow(step("s3", "question", "Job ZIP?", button("b5", "s4"))),
        flow(step("s3", "question", "Which?", button("b5", "s4"), save_as="machine")),
        flow(step("s3", "condition", "", button("b5", "s4", value="yes"))),
        flow(step("s9", "end", "Quote request", button("b20", "s1"), mode="quote")),
        flow(
            step(
                "s3",
                "menu",
                "Operator?",
                button("b5", "s4", value="maybe"),
                save_as="operator",
            )
        ),
        flow(
            step(
                "s3",
                "condition",
                "",
                button("b5", "s4", value="yes"),
                button("b20", "s4", value="no"),
                test={"var": "name", "op": "is", "value": "Pat"},
            )
        ),
    ],
)
def test_format(data):
    assert "format" in errors(data)


# Rule 2: lines.


@pytest.mark.parametrize(
    ("target", "code"), [(None, "no_target"), ("s50", "bad_target"), ("s3", "self_target")]
)
def test_a_button_must_lead_to_another_step(target, code):
    data = flow(step("s3", "question", "Job ZIP?", button("b5", target), save_as="zip"))
    issue = found(data)[code]
    assert (issue.step, issue.button) == ("s3", "b5")
    assert "'Next' button on 'Job ZIP?'" in issue.message
    assert "dead_end" not in errors(data)


# Rule 3: wording.


def test_empty_wording():
    data = flow(step("s3", "question", "  ", button("b5", "s4"), save_as="zip"))
    assert found(data)["empty_text"].step == "s3"


@pytest.mark.parametrize("label", ["", "  "])
def test_empty_label(label):
    data = flow(step("s3", "question", "Job ZIP?", button("b5", "s4", label), save_as="zip"))
    assert errors(data) == {"empty_label"}


def test_duplicate_labels():
    data = flow(
        step(
            "s1",
            "menu",
            "Which machine do you want?",
            button("b1", "s2", "317G", value="317g"),
            button("b2", "s2", "317g", value="35p"),
            save_as="machine",
        )
    )
    assert errors(data) == {"duplicate_label"}


# Rules 4 and 5: dead ends and circles.


def test_a_dead_end():
    data = flow(step("s3", "menu", "Stuck here"))
    issue = found(data)["dead_end"]
    assert issue.step == "s3"
    assert "'Stuck here' is a dead end" in issue.message


def test_a_circle_with_no_way_out():
    data = flow(
        step("s3", "question", "Job ZIP?", button("b5", "s4"), save_as="zip"),
        step("s4", "question", "Start when?", button("b6", "s3"), save_as="start_at"),
    )
    traps = [i for i in check(data, CAT, TEAM) if i.code == "dead_end"]
    assert {i.step for i in traps} == {"s3", "s4"}
    assert "can never finish" in traps[0].message


def test_a_circle_left_only_by_a_person_is_fine():
    data = flow(
        step(
            "s3",
            "menu",
            "Help?",
            button("b5", "s10", "Again"),
            button("b20", "s10", "Call me", actions=[{"id": "a1", "type": "handover"}]),
            button("b21", "s4", "Go on"),
        ),
        step("s10", "message", "Once more.", button("b22", "s3")),
    )
    assert "dead_end" not in errors(data)


def test_a_circle_that_never_asks_anything():
    data = flow(
        step("s3", "message", "Round", button("b5", "s10")),
        step("s10", "action", "", button("b20", "s3")),
    )
    assert errors(data) >= {"silent_loop"}
    assert "'Round'" in found(data)["silent_loop"].message
    assert "dead_end" not in errors(data)


# Rule 6: the quote end.


def test_the_quote_end_needs_a_name_and_phone():
    data = flow(
        step("s6", "question", "Your name?", button("b8", "s7"), save_as="name", optional=True)
    )
    assert errors(data) == {"no_phone_or_name"}
    data = flow(step("s5", "question", "Return when?", button("b7", "s9"), save_as="return_at"))
    message = found(data)["no_phone_or_name"].message
    assert "their name and their phone number" in message


def test_no_quote_end():
    data = flow(step("s9", "end", "Bye", mode="close"))
    assert errors(data) == {"no_quote_end"}


# Rule 7: equipment.


def test_unknown_machine_and_attachment():
    cat = replace(CAT, machines={"317g": "317G"}, attachments={})
    assert errors(flow(), cat=cat) == {"unknown_machine", "unknown_attachment"}


def test_attachments_without_a_machine():
    data = flow()
    data["steps"][0]["buttons"].append(button("b20", "s2", "Other"))
    assert errors(data) == {"attachments_without_machine"}


def test_an_attachment_no_machine_there_takes():
    cat = replace(CAT, fits={"317g": frozenset(), "35p": frozenset()})
    assert errors(flow(), cat=cat) == {"attachment_fits_none"}


def test_a_shared_attachment_menu_warns():
    cat = replace(CAT, fits={"317g": frozenset({"hammer"}), "35p": frozenset()})
    issue = found(flow(), "warning", cat=cat)["attachment_hidden"]
    assert issue.message == "'Hydraulic hammer' on 'Any attachments?' will be hidden for 35P."
    assert errors(flow(), cat=cat) == set()


# Rule 8: dates.


def test_return_before_start():
    data = flow(
        step("s3", "question", "Job ZIP?", button("b5", "s5"), save_as="zip"),
        step("s5", "question", "Return when?", button("b7", "s4"), save_as="return_at"),
        step("s4", "question", "Start when?", button("b6", "s6"), save_as="start_at"),
    )
    assert errors(data) == {"return_before_start"}


# Rule 9: actions.


@pytest.mark.parametrize(
    ("action", "code"),
    [
        (email(to={"kind": "user", "value": "9"}), "inactive_user"),
        (email(to={"kind": "user"}), "no_recipient"),
        (email(to={"kind": "role", "value": "Nobody"}), "no_recipient"),
        (email(to={"kind": "custom", "value": "not an address"}), "no_recipient"),
        (email(to={"kind": "main_number"}), "no_recipient"),
        ({"type": "send_email", "subject": "s", "body": "b"}, "no_recipient"),
        (email(subject=" "), "empty_subject"),
        (email(body=""), "empty_body"),
        (email(body="Hi {nickname}"), "unknown_field"),
        (email(subject="Hi {name"), "unknown_field"),
        (email(to={"kind": "visitor"}), "visitor_needs_template"),
        (
            {"type": "send_email", "to": {"kind": "visitor"}, "template": "8"},
            "visitor_needs_template",
        ),
        ({"type": "handover"}, "action_never_runs"),
    ],
)
def test_action_errors(action, code):
    assert errors(quote_with(action)) == {code}


def test_a_visitor_template_on_the_quote_end_is_fine():
    action = {"type": "send_email", "to": {"kind": "visitor"}, "template": "7"}
    assert check(quote_with(action), CAT, TEAM) == []


def test_a_team_alert_needs_no_recipient_or_wording():
    assert check(quote_with({"type": "notify_team"}), CAT, TEAM) == []
    assert errors(quote_with({"type": "notify_team", "body": "{nickname}"})) == {"unknown_field"}


def test_the_visitor_cannot_be_written_to_before_the_quote_is_sent():
    action = {"id": "a1", "type": "send_email", "to": {"kind": "visitor"}, "template": "7"}
    data = flow(
        step("s3", "question", "Job ZIP?", button("b5", "s4", actions=[action]), save_as="zip")
    )
    assert errors(data) == {"visitor_not_allowed"}


def test_an_action_on_a_tick_box_never_runs():
    data = flow()
    data["steps"][1]["buttons"][0]["actions"] = [{"id": "a1", **email()}]
    assert errors(data) == {"action_never_runs"}


# Warnings.


def test_unreachable_step():
    data = flow(step("s10", "message", "Lonely words", button("b20", "s9")))
    assert warnings(data) == {"unreachable"}
    assert errors(data) == set()


def test_condition_on_an_answer_not_asked_yet():
    data = flow(
        step("s2", "menu", "Any attachments?", button("b4", "s10")),
        step(
            "s10",
            "condition",
            "Named?",
            button("b20", "s3", value="yes"),
            button("b21", "s3", value="no"),
            test={"var": "name", "op": "is_set"},
        ),
    )
    assert warnings(data) == {"not_asked_yet"}
    assert errors(data) == set()


def test_conditions_follow_the_answers():
    """Only the 35P goes past the question for the ZIP code."""
    data = flow(
        step(
            "s2",
            "condition",
            "35P?",
            button("b3", "s4", value="yes"),
            button("b4", "s3", value="no"),
            test={"var": "machine", "op": "is", "value": "35p"},
        )
    )
    assert errors(data) == set()
    assert "the ZIP code" in found(data, "warning")["missing_details"].message


def test_includes_follows_the_ticks():
    data = flow(
        step(
            "s3",
            "condition",
            "Hammer?",
            button("b5", "s4", value="yes"),
            button("b20", "s10", value="no"),
            test={"var": "attachments", "op": "includes", "value": "hammer"},
        ),
        step("s10", "menu", "No way on"),
    )
    assert found(data)["dead_end"].step == "s10"


@pytest.mark.parametrize("text", ["From $200", "The 35P is Available"])
def test_price_and_availability_wording(text):
    data = flow(step("s3", "question", text, button("b5", "s4"), save_as="zip"))
    assert warnings(data) == {"price_wording"}


def test_long_label():
    data = flow(step("s3", "question", "Job ZIP?", button("b5", "s4", "x" * 26), save_as="zip"))
    assert warnings(data) == {"long_label"}


def test_long_text_message():
    action = {"type": "send_sms", "to": {"kind": "all_users"}, "body": "x" * 161}
    assert warnings(quote_with(action)) == {"long_sms"}
    action = {"type": "send_sms", "to": {"kind": "visitor"}, "template": "8"}
    assert warnings(quote_with(action)) == {"long_sms"}


def test_empty_role_and_main_number():
    assert warnings(quote_with(email(to={"kind": "role", "value": "Staff"}))) == {"empty_recipient"}
    action = {"type": "send_sms", "to": {"kind": "main_number"}, "body": "New lead"}
    assert warnings(quote_with(action), team=replace(TEAM, main_number="")) == {"empty_recipient"}


def test_too_many_paths(monkeypatch):
    monkeypatch.setattr(rules, "MAX_STATES", 3)
    assert errors(flow()) == {"too_big"}


def test_errors_come_first():
    data = flow(step("s3", "question", "Pay $1", button("b5", None), save_as="zip"))
    levels = [i.level for i in check(data, CAT, TEAM)]
    assert levels == sorted(levels, key=lambda level: level != "error")


def test_the_copied_lists_match_messaging():
    assert rules.FIELDS == render.FIELDS
    assert (rules.GSM7, rules.GSM7_EXTENDED) == (segments.GSM7, segments.GSM7_EXTENDED)
    for text in ["", "x" * 160, "x" * 161, "€" * 81, "é" * 160, "ł" * 70, "ł" * 71]:
        assert rules._one_segment(text) == (segments.segments(text) <= 1)


def chain(length):
    """The small flow with `length` messages in a row before the machine menu."""
    messages = [
        step(f"s{100 + n}", "message", f"Line {n}", button(f"b{100 + n}", f"s{101 + n}"))
        for n in range(length)
    ]
    messages[-1]["buttons"][0]["target"] = "s1"
    return flow(*messages) | {"start": "s100", "next": 500}


def test_more_steps_in_a_row_than_the_engine_walks_block_publishing():
    assert errors(chain(rules.MAX_HOPS - 1)) == set()
    assert errors(chain(rules.MAX_HOPS)) == {"too_many_steps"}


@pytest.mark.parametrize("length", [rules.MAX_HOPS - 1, rules.MAX_HOPS])
def test_the_chain_limit_is_the_engines(length):
    started = engine.start(graph.load_graph(chain(length)), CAT, NOW)
    assert (started.view.kind == "phone") == (length >= rules.MAX_HOPS)


def test_a_message_to_the_team_before_name_and_phone_gets_a_warning():
    alert = {"id": "a1", "type": "send_email", "to": {"kind": "all_users"}, "subject": "s"}
    early = flow()
    early["steps"][0]["buttons"][0]["actions"] = [{**alert, "body": "{name} {phone}"}]
    assert "alert_before_details" in warnings(early)
    plain = flow()
    plain["steps"][0]["buttons"][0]["actions"] = [{**alert, "body": "Someone chose {machine}"}]
    assert "alert_before_details" not in warnings(plain)
    ready = quote_with({"type": "notify_team"})
    assert "alert_before_details" not in warnings(ready)


def test_a_machine_button_that_saves_none_gets_a_warning():
    data = flow()
    data["steps"][0]["buttons"].append(button("b20", "s2", "Trencher"))
    [issue] = [i for i in check(data, CAT, TEAM) if i.code == "no_machine_saved"]
    assert (issue.step, issue.button, issue.level) == ("s1", "b20", "warning")


def test_the_starting_wording_gets_a_warning():
    data = flow(step("s6", "question", "New question", button("b8", "s7"), save_as="name"))
    assert "starting_wording" in warnings(data)
