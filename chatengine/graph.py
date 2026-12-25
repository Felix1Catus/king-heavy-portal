"""Reads a flow from plain JSON data. The schema in chat.md section 2 is the contract.

A draft may be incomplete (a button with no target). Whether a flow is fit to publish is a
separate question from whether it can be read.
"""

import json
import re
from pathlib import Path

from .types import Action, Button, Graph, Step, Test

DEFAULT_FLOW = Path(__file__).with_name("default_flow.json")

KINDS = ("message", "menu", "question", "condition", "action", "end")
SAVE_AS = (
    "machine",
    "attachments",
    "operator",
    "delivery",
    "zip",
    "start_at",
    "return_at",
    "name",
    "phone",
    "email",
    "note",
)
ACTION_TYPES = ("create_lead", "send_email", "send_sms", "notify_team", "handover")
RECIPIENTS = ("all_users", "role", "user", "main_number", "visitor", "custom")


class GraphFormatError(ValueError):
    pass


def default_flow():
    """The flow a new portal starts with, as plain data."""
    return json.loads(DEFAULT_FLOW.read_text())


def _need(condition, message):
    if not condition:
        raise GraphFormatError(message)


def _keys(data, where, required, optional=()):
    _need(isinstance(data, dict), f"{where} is not an object")
    missing = [key for key in required if key not in data]
    extra = [key for key in data if key not in required and key not in optional]
    _need(not missing, f"{where} is missing {', '.join(missing)}")
    _need(not extra, f"{where} has unknown {', '.join(extra)}")


def _text(value, where, most=None, least=0):
    _need(isinstance(value, str), f"{where} is not text")
    _need(len(value) >= least and (most is None or len(value) <= most), f"{where} has a bad length")
    return value


def _int(value, where):
    _need(type(value) is int, f"{where} is not a whole number")
    return value


def _id(value, prefix, where):
    _need(
        isinstance(value, str) and re.fullmatch(prefix + "[0-9]+", value),
        f"{where} is not a {prefix} id",
    )
    return value


def _list(value, where, most=None):
    _need(
        isinstance(value, list) and (most is None or len(value) <= most), f"{where} is not a list"
    )
    return value


def _action(data):
    _keys(data, "an action", ("id", "type"), ("to", "subject", "body", "template"))
    action_id = _id(data["id"], "a", "an action id")
    _need(data["type"] in ACTION_TYPES, f"{action_id} has an unknown type")
    to = data.get("to")
    if "to" in data:
        _need(isinstance(to, dict) and to.get("kind") in RECIPIENTS, f"{action_id} has a bad to")
        _text(to.get("value", ""), f"{action_id} to.value")
    return Action(
        id=action_id,
        type=data["type"],
        to=dict(to) if to is not None else None,
        subject=_text(data.get("subject", ""), f"{action_id} subject", 150),
        body=_text(data.get("body", ""), f"{action_id} body", 2000),
        template=_text(data.get("template", ""), f"{action_id} template"),
    )


def _actions(data):
    return tuple(_action(item) for item in _list(data.get("actions", []), "actions"))


def _button(data):
    _keys(data, "a button", ("id", "label", "target"), ("value", "actions"))
    button_id = _id(data["id"], "b", "a button id")
    return Button(
        id=button_id,
        label=_text(data["label"], f"{button_id} label", 60, 1),
        target=None if data["target"] is None else _id(data["target"], "s", f"{button_id} target"),
        value=_text(data["value"], f"{button_id} value") if "value" in data else None,
        actions=_actions(data),
    )


def _test(data):
    _keys(data, "a test", ("var", "op"), ("value",))
    _need(data["op"] in ("is", "is_not", "includes", "is_set"), "a test has an unknown op")
    return Test(
        var=_text(data["var"], "test var"),
        op=data["op"],
        value=_text(data.get("value", ""), "test value"),
    )


def _step(data):
    _keys(
        data,
        "a step",
        ("id", "kind", "x", "y", "text", "buttons"),
        ("save_as", "select", "optional", "test", "mode", "done_text", "actions"),
    )
    step_id = _id(data["id"], "s", "a step id")
    _need(data["kind"] in KINDS, f"{step_id} has an unknown kind")
    for key, allowed in (
        ("save_as", SAVE_AS),
        ("select", ("one", "many")),
        ("mode", ("quote", "close")),
    ):
        _need(key not in data or data[key] in allowed, f"{step_id} has a bad {key}")
    _need(isinstance(data.get("optional", False), bool), f"{step_id} optional is not yes or no")
    return Step(
        id=step_id,
        kind=data["kind"],
        x=_int(data["x"], f"{step_id} x"),
        y=_int(data["y"], f"{step_id} y"),
        text=_text(data["text"], f"{step_id} text", 1000),
        buttons=tuple(_button(b) for b in _list(data["buttons"], f"{step_id} buttons", 12)),
        save_as=data.get("save_as"),
        select=data.get("select", "one"),
        optional=data.get("optional", False),
        test=_test(data["test"]) if "test" in data else None,
        mode=data.get("mode"),
        done_text=_text(data.get("done_text", ""), f"{step_id} done_text", 1000),
        actions=_actions(data),
    )


def load_graph(raw):
    """A Graph from plain data, or GraphFormatError."""
    _keys(raw, "the flow", ("schema", "start", "next", "steps"))
    # A later format is upgraded here, in memory, so published versions are never rewritten.
    _need(type(raw["schema"]) is int and raw["schema"] == 1, "unknown flow schema")
    items = _list(raw["steps"], "steps", 200)
    _need(items, "the flow has no steps")
    steps = {}
    for item in items:
        step = _step(item)
        _need(step.id not in steps, f"{step.id} is used twice")
        steps[step.id] = step
    start = _id(raw["start"], "s", "start")
    _need(start in steps, "start is not a step")
    _need(_int(raw["next"], "next") >= 1, "next is too small")
    return Graph(start=start, next=raw["next"], steps=steps)
