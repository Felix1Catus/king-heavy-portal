"""B1: the flow format, its loader and the default flow."""

import json
import re
from pathlib import Path

import jsonschema
import pytest

from chatengine import graph
from tests.unit.chat_helpers import CAT, FLOW, Chat

SCHEMA = json.loads((Path(__file__).parent / "fixtures" / "flow_schema.json").read_text())
OPENING = (
    "Sure thing, I can help you with that! Can you confirm what you're looking to rent from "
    "the menu?"
)


def test_the_default_flow_passes_the_schema():
    jsonschema.Draft202012Validator(SCHEMA).validate(graph.default_flow())


def test_the_default_flow_ids_stay_below_next_and_lines_go_somewhere():
    buttons = [b for step in FLOW.steps.values() for b in step.buttons]
    ids = [b.id for b in buttons]
    assert len(ids) == len(set(ids))
    assert all(int(i[1:]) < FLOW.next for i in [*ids, *FLOW.steps])
    for step in FLOW.steps.values():
        for button in step.buttons:
            if button.target is None:
                assert step.select == "many"
                assert button.value
            else:
                assert button.target in FLOW.steps


def test_machine_and_attachment_values_are_in_the_catalog():
    for step in FLOW.steps.values():
        for button in step.buttons:
            if button.value and step.save_as == "machine":
                assert button.value in CAT.machines
            if button.value and step.save_as == "attachments":
                assert button.value in CAT.attachments


def test_the_opening_message_and_machines_are_as_briefed():
    chat = Chat()
    assert chat.view.text == OPENING
    assert chat.said() == [OPENING]
    assert chat.labels() == ["317G", "325G", "35P", "Other"]


@pytest.mark.parametrize(
    ("machine", "attachments"),
    [
        ("317G", ["Hydraulic hammer", "Rock grapple", "Pallet forks", "Digging bucket"]),
        ("325G", ["Hydraulic hammer", "Rock grapple", "Pallet forks", "Digging bucket"]),
        ("35P", ["Hydraulic hammer", "Digging bucket"]),
    ],
)
def test_each_machine_offers_its_attachments(machine, attachments):
    chat = Chat()
    chat.press(machine)
    assert chat.view.text == f"Any attachments for the {machine}?"
    assert chat.labels() == [*attachments, "Continue"]


@pytest.mark.parametrize(
    ("job", "code"),
    [
        ("Grading or land clearing", "325g"),
        ("Tight or residential yard", "317g"),
        ("Digging or trenching", "35p"),
        ("Breaking concrete", "325g"),
    ],
)
def test_each_job_suggests_a_machine(job, code):
    chat = Chat()
    chat.press("Other")
    chat.press(job)
    assert chat.state.answers["machine"] == code
    assert chat.view.text == f"Any attachments for the {CAT.machines[code]}?"
    suggested = any("hydraulic hammer" in text for text in chat.said())
    assert suggested == (job == "Breaking concrete")


def test_another_job_goes_to_a_person():
    chat = Chat()
    chat.press("Other")
    chat.press("Something else")
    assert chat.view.step == "@phone"
    assert "machine" not in chat.state.answers
    chat.answer("904-555-0142")
    assert chat.view.step == "@handed_over"


def test_the_default_wording_claims_no_price_or_availability():
    raw = json.dumps(graph.default_flow()).lower()
    assert not re.search(r"\$|available|availability|in stock|price|free\b|per day", raw)


@pytest.mark.parametrize(
    "break_it",
    [
        lambda f: f.update(schema=2),
        lambda f: f.update(start="s99"),
        lambda f: f.update(steps=[]),
        lambda f: f.update(extra=1),
        lambda f: f["steps"].append(f["steps"][0]),
        lambda f: f["steps"][0].update(kind="quiz"),
        lambda f: f["steps"][0].update(x=1.5),
        lambda f: f["steps"][0].update(save_as="colour"),
        lambda f: f["steps"][0]["buttons"][0].update(label=""),
        lambda f: f["steps"][0]["buttons"][0].pop("target"),
        lambda f: f["steps"][0]["buttons"][0].update(actions=[{"id": "a9", "type": "fax"}]),
    ],
)
def test_a_wrong_format_is_refused(break_it):
    flow = graph.default_flow()
    break_it(flow)
    with pytest.raises(graph.GraphFormatError):
        graph.load_graph(flow)


def test_a_draft_may_have_a_loose_button():
    flow = graph.default_flow()
    flow["steps"][0]["buttons"][0]["target"] = None
    loaded = graph.load_graph(flow)
    chat = Chat(loaded)
    chat.press("317G")
    # Published flows cannot hold this; if one ever does, a person takes over.
    assert chat.view.step == "@phone"
