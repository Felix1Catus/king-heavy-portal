"""The editor's changes to a draft flow, per-person undo, and the canvas shapes (chat.md 7).

Pure: no Django. The graph is the plain dict of chat.md section 2 and is never changed in
place. Each button owns its own "target", so renaming, removing or reordering one button
cannot disturb another button's line.

A change record says what one edit did:

    {"s3": {"text": [before, after], "x": [before, after]},  # None: the field was not there
     "s9": {"*": [None, step]},                              # a new step; [step, None]: deleted
     "start": {"start": [before, after]}}

Undo writes "before" back only where nothing has changed since, so it never reverts a
colleague's work. "next" is in no record: ids are never used twice.
"""

import copy
import re
from dataclasses import dataclass

from .graph import ACTION_TYPES, KINDS, RECIPIENTS, SAVE_AS, GraphFormatError, load_graph

GRID = 20
MAX_TEXT = 1000
MAX_LABEL = 60
MAX_SUBJECT = 150
MAX_BODY = 2000
MAX_STEPS = 200
MAX_BUTTONS = 12
FAR = 100_000  # no step is placed further out than this

CANNOT_UNDO = "Someone changed this since, so it cannot be undone."
CANNOT_REDO = "Someone changed this since, so it cannot be redone."
ADMIN_ONLY = "Only an Admin can add, change or copy a message to a typed-in address."
LOCKED_BADGE = "Consent, Summary, Confirm"

SINGLE = ("message", "question", "action")  # exactly one button, never a choice
# The settings that belong to one kind of step. "actions" may be on any step.
FIELDS = {
    "menu": ("save_as", "select"),
    "question": ("save_as", "optional"),
    "condition": ("test",),
    "end": ("mode", "done_text"),
}
NEW_TEXT = {
    "message": "New message",
    "menu": "New menu",
    "question": "New question",
    "condition": "Which way should the chat go?",
    "action": "Send an alert",
    "end": "Thank you, that is all.",
}
ACTION_KEYS = ("to", "subject", "body", "template")
WRITES = ("send_email", "send_sms", "notify_team")  # the types that send something


class GraphError(ValueError):
    """A change that cannot be made. The message is shown to the user as is."""


@dataclass(frozen=True)
class Edit:
    graph: dict  # the new draft
    changes: dict  # empty when nothing changed: keep no undo step for it
    selected: str | None  # step to show in the panel; "" closes it, None leaves it


# Reading the graph and the request.


def find_step(graph, step_id):
    return next((s for s in graph["steps"] if s["id"] == step_id), None)


def title(step):
    return f"Step {step['id'][1:]}"


def _step(graph, step_id):
    step = find_step(graph, step_id)
    if step is None:
        raise GraphError("That step no longer exists.")
    return step


def _button(step, button_id):
    for button in step["buttons"]:
        if button["id"] == button_id:
            return button
    raise GraphError("That button no longer exists.")


def _str(data, key, most=None, default=""):
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise GraphError("That change could not be read.")
    value = value.replace("\r\n", "\n").strip()
    return value[:most].rstrip() if most else value


def _flag(value):
    return value in (True, 1, "true", "True", "on", "1", "yes")


def _one_of(value, allowed, message="That change could not be read."):
    if value not in allowed:
        raise GraphError(message)
    return value


def _new_id(graph, prefix):
    graph["next"] += 1
    return f"{prefix}{graph['next']}"


def _snap(value):
    value = max(-FAR, min(FAR, float(value)))
    return int(round(value / GRID) * GRID)


def _height(step):
    """About how tall the editor draws a step, so a new one is not put on top of it."""
    return max(160, 120 + 30 * len(step["buttons"]))


def _free_spot(graph, x, y):
    """Snap to the grid, then move down until no other step is right there."""
    x, y = _snap(x), _snap(y)
    while any(abs(s["x"] - x) < 240 and -160 < y - s["y"] < _height(s) for s in graph["steps"]):
        y += 2 * GRID
    return x, y


def _room_for_a_step(graph):
    if len(graph["steps"]) >= MAX_STEPS:
        raise GraphError(f"A chat can have at most {MAX_STEPS} steps.")


def _is_tick_box(step, button):
    return step["kind"] == "menu" and step.get("select") == "many" and "value" in button


def _value_from(step, label):
    """A saved value for a new tick box, unlike the others on the step."""
    used = {b.get("value") for b in step["buttons"]}
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "option"
    value, number = base, 1
    while value in used:
        number += 1
        value = f"{base}_{number}"
    return value


def _label(data):
    label = _str(data, "label", MAX_LABEL)
    if not label:
        raise GraphError("A button needs some wording.")
    return label


# The edits. Each takes (graph, data), changes the graph in place and returns the id of the
# step to show in the panel, or None to leave the panel alone.


def _move(graph, data):
    for item in data["moves"]:
        step = _step(graph, item["id"])
        step["x"], step["y"] = _snap(item["x"]), _snap(item["y"])


def _connect(graph, data):
    """Draw, reroute (same button, new target) or remove (empty target) a line."""
    step = _step(graph, data.get("step"))
    button = _button(step, data.get("button"))
    target = _str(data, "target") or None
    if target:
        if target == step["id"]:
            raise GraphError("A button cannot go back to its own step.")
        _step(graph, target)
        if _is_tick_box(step, button):
            raise GraphError("A tick box has no line. Connect the Continue button instead.")
    button["target"] = target


def _plain_button(graph, label, value=None):
    button = {"id": _new_id(graph, "b"), "label": label, "target": None}
    if value is not None:
        button["value"] = value
    return button


def _reshape(graph, step):
    """Give the step the buttons and settings its kind allows, keeping what lines it can."""
    kind, buttons = step["kind"], step["buttons"]
    for name in ("save_as", "select", "optional", "test", "mode", "done_text"):
        if name not in FIELDS.get(kind, ()):
            step.pop(name, None)
    if kind == "end":
        step["buttons"] = []
        step.setdefault("mode", "close")
    elif kind in SINGLE:
        # The Continue of a tick-box menu first, else the first button with a line.
        kept = next((b for b in buttons if "value" not in b and b["target"]), None)
        kept = kept or next((b for b in buttons if b["target"]), None)
        kept = kept or (buttons[0] if buttons else _plain_button(graph, "Next"))
        kept.pop("value", None)
        step["buttons"] = [kept]
        if kind == "question":
            step.setdefault("save_as", "note")
    elif kind == "condition":
        pair = sorted(buttons, key=lambda b: not b["target"])[:2]  # keep the lines
        while len(pair) < 2:
            pair.append(_plain_button(graph, "No" if pair else "Yes"))
        for button, value, label in zip(pair, ("yes", "no"), ("Yes", "No"), strict=True):
            button["value"], button["label"] = value, label
        step["buttons"] = pair
        step.setdefault("test", {"var": "machine", "op": "is_set"})
    else:
        step.setdefault("select", "one")
        if not buttons:
            step["buttons"] = [_plain_button(graph, "Next")]


def _tick_boxes(graph, step):
    """One button without a value (Continue); every other one a tick box without a line."""
    buttons = step["buttons"]
    onward = next((b for b in buttons if "value" not in b), None)
    if onward is None:
        if len(buttons) >= MAX_BUTTONS:
            raise GraphError("Remove a button first: there is no room for Continue.")
        onward = _plain_button(graph, "Continue")
        buttons.append(onward)
    onward["target"] = onward["target"] or next((b["target"] for b in buttons if b["target"]), None)
    for button in buttons:
        if button is not onward:
            button.setdefault("value", _value_from(step, button["label"]))
            button["target"] = None


def _add_step(graph, data):
    _room_for_a_step(graph)
    kind = _one_of(_str(data, "kind") or "menu", KINDS)
    x, y = _free_spot(graph, data.get("x", 0), data.get("y", 0))
    step = {"id": _new_id(graph, "s"), "kind": kind, "x": x, "y": y}
    step.update(text=NEW_TEXT[kind], buttons=[])
    _reshape(graph, step)
    graph["steps"].append(step)
    return step["id"]


def _copy_step(graph, data):
    """The copy keeps the wording and where each button goes; ids are new."""
    source = _step(graph, data.get("step"))
    _room_for_a_step(graph)
    step = copy.deepcopy(source)
    step["x"], step["y"] = _free_spot(graph, source["x"] + 260, source["y"])
    step["id"] = _new_id(graph, "s")
    for button in step["buttons"]:
        button["id"] = _new_id(graph, "b")
    for holder in (step, *step["buttons"]):
        for action in holder.get("actions", []):
            action["id"] = _new_id(graph, "a")
    graph["steps"].append(step)
    return step["id"]


def _delete_step(graph, data):
    step_id = _step(graph, data.get("step"))["id"]
    if step_id == graph["start"]:
        raise GraphError("This is the first step of the chat, so it cannot be deleted.")
    graph["steps"] = [s for s in graph["steps"] if s["id"] != step_id]
    for step in graph["steps"]:
        for button in step["buttons"]:
            if button["target"] == step_id:
                button["target"] = None
    return ""


def _set_text(graph, data):
    _step(graph, data.get("step"))["text"] = _str(data, "text", MAX_TEXT)


def _put(holder, key, value):
    """Set an optional setting; an empty one is taken out."""
    if value:
        holder[key] = value
    else:
        holder.pop(key, None)


def _set_step(graph, data):
    """The panel's settings. Only the keys that are sent are changed.

    kind, save_as, select, optional, mode, done_text, and the condition as "test"
    ({var, op, value}) or as test_var, test_op, test_value.
    """
    step = _step(graph, data.get("step"))
    if "kind" in data:
        kind = _one_of(data["kind"], KINDS)
        if kind != step["kind"]:
            step["kind"] = kind
            _reshape(graph, step)
    allowed = FIELDS.get(step["kind"], ())
    sent = [k for k in ("save_as", "select", "optional", "mode", "done_text") if k in data]
    test_sent = "test" in data or any(k in data for k in ("test_var", "test_op", "test_value"))
    if any(k not in allowed for k in sent) or (test_sent and "test" not in allowed):
        raise GraphError("This kind of step does not have that setting.")
    if "save_as" in data:
        _put(step, "save_as", _one_of(_str(data, "save_as"), ("", *SAVE_AS)))
    if "select" in data:
        step["select"] = _one_of(data["select"], ("one", "many"))
        if step["select"] == "many":
            _tick_boxes(graph, step)
    if "optional" in data:
        _put(step, "optional", _flag(data["optional"]))
    if "mode" in data:
        step["mode"] = _one_of(data["mode"], ("quote", "close"))
    if "done_text" in data:
        _put(step, "done_text", _str(data, "done_text", MAX_TEXT))
    if test_sent:
        given = data.get("test")
        if given is None:
            given = {k[5:]: data[k] for k in ("test_var", "test_op", "test_value") if k in data}
        test = {**step.get("test", {"var": "machine", "op": "is_set"}), **given}
        clean = {"var": _str(test, "var"), "op": _str(test, "op")}
        _one_of(clean["var"], SAVE_AS)
        _one_of(clean["op"], ("is", "is_not", "includes", "is_set"))
        if clean["op"] != "is_set":
            _put(clean, "value", _str(test, "value", MAX_LABEL))
        step["test"] = clean


def _menu(step, message):
    if step["kind"] != "menu":
        raise GraphError(message)


def _add_button(graph, data):
    step = _step(graph, data.get("step"))
    _menu(step, "Only a menu step can have more buttons.")
    if len(step["buttons"]) >= MAX_BUTTONS:
        raise GraphError(f"A step can have at most {MAX_BUTTONS} buttons.")
    label = _label(data)
    value = _str(data, "value", MAX_LABEL) or None
    if step.get("select") != "many":
        step["buttons"].append(_plain_button(graph, label, value))
        return
    # A new tick box goes above Continue.
    button = _plain_button(graph, label, value or _value_from(step, label))
    at = next((i for i, b in enumerate(step["buttons"]) if "value" not in b), len(step["buttons"]))
    step["buttons"].insert(at, button)


def _rename_button(graph, data):
    step = _step(graph, data.get("step"))
    _button(step, data.get("button"))["label"] = _label(data)


def _set_value(graph, data):
    """What a press or tick saves, for example the machine code."""
    step = _step(graph, data.get("step"))
    button = _button(step, data.get("button"))
    _menu(step, "Only a menu button saves a value.")
    value = _str(data, "value", MAX_LABEL)
    if step.get("select") == "many" and bool(value) != ("value" in button):
        raise GraphError("A tick box menu has tick boxes with a value and one Continue button.")
    _put(button, "value", value)


def _remove_button(graph, data):
    step = _step(graph, data.get("step"))
    button = _button(step, data.get("button"))
    _menu(step, "This kind of step needs its buttons.")
    if step.get("select") == "many" and "value" not in button:
        raise GraphError("A tick box menu needs its Continue button.")
    if len(step["buttons"]) == 1:
        raise GraphError("A menu needs at least one button.")
    step["buttons"].remove(button)


def _move_button(graph, data):
    step = _step(graph, data.get("step"))
    buttons = step["buttons"]
    old = buttons.index(_button(step, data.get("button")))
    new = old + (-1 if str(data.get("delta")) == "-1" else 1)
    if 0 <= new < len(buttons):
        buttons[old], buttons[new] = buttons[new], buttons[old]


# Actions sit on a step, or on one of its buttons when "button" is sent.


def _holder(graph, data):
    step = _step(graph, data.get("step"))
    return _button(step, data["button"]) if data.get("button") else step


def _find_action(holder, action_id):
    for action in holder.get("actions", []):
        if action["id"] == action_id:
            return action
    raise GraphError("That action no longer exists.")


def _fill_action(action, data):
    """The recipient comes as "to" ({kind, value}) or as to_kind and to_value."""
    if "type" in data:
        action["type"] = _one_of(data["type"], ACTION_TYPES)
    if "to" in data or "to_kind" in data or "to_value" in data:
        to = data.get("to")
        if to is None:
            to = dict(action.get("to", {}))
            to.update({k[3:]: data[k] for k in ("to_kind", "to_value") if k in data})
            if data.get("to_kind") and "to_value" not in data:
                if data["to_kind"] != action.get("to", {}).get("kind"):
                    to.pop("value", None)  # a role name is no address
        kind = _str(to, "kind")
        if kind:
            clean = {"kind": _one_of(kind, RECIPIENTS)}
            _put(clean, "value", _str(to, "value", 254))
            action["to"] = clean
        else:
            action.pop("to", None)
    for key, most in (("subject", MAX_SUBJECT), ("body", MAX_BODY), ("template", 100)):
        if key in data:
            value = _str(data, key, most)
            if key == "subject":
                value = " ".join(value.split())
            _put(action, key, value)
    if action["type"] not in WRITES:
        for key in ACTION_KEYS:
            action.pop(key, None)


def _add_action(graph, data):
    holder = _holder(graph, data)
    action = {"id": _new_id(graph, "a"), "type": _one_of(data.get("type"), ACTION_TYPES)}
    _fill_action(action, data)
    holder.setdefault("actions", []).append(action)


def _set_action(graph, data):
    _fill_action(_find_action(_holder(graph, data), data.get("action")), data)


def _remove_action(graph, data):
    holder = _holder(graph, data)
    holder["actions"].remove(_find_action(holder, data.get("action")))
    if not holder["actions"]:
        del holder["actions"]


EDITS = {
    f.__name__[1:]: f
    for f in (
        _move,
        _connect,
        _add_step,
        _copy_step,
        _delete_step,
        _set_text,
        _set_step,
        _add_button,
        _rename_button,
        _set_value,
        _remove_button,
        _move_button,
        _add_action,
        _set_action,
        _remove_action,
    )
}


# Applying an edit, undo and redo.


def _actions_by_id(graph):
    return {
        action["id"]: action
        for step in graph["steps"]
        for holder in (step, *step["buttons"])
        for action in holder.get("actions", [])
    }


def _guard_custom(before, after):
    """Adding, changing or copying a typed-in recipient is for Admins; removing is not."""
    old = _actions_by_id(before)
    for action_id, action in _actions_by_id(after).items():
        was = old.get(action_id)
        if action != was and any(
            a and a.get("to", {}).get("kind") == "custom" for a in (was, action)
        ):
            raise GraphError(ADMIN_ONLY)


def apply(graph, op, data, *, allow_custom=False):
    """One edit from the editor. `graph` is left as it was; GraphError says why not."""
    edit = EDITS.get(op) if isinstance(op, str) else None
    if edit is None:
        raise GraphError("That change is not known.")
    new = copy.deepcopy(graph)
    try:
        selected = edit(new, data)
        load_graph(new)  # no edit may leave a draft that cannot be read
    except (GraphError, GraphFormatError) as error:
        if isinstance(error, GraphFormatError):
            raise GraphError("That change could not be made.") from error
        raise
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as error:
        raise GraphError("That change could not be read.") from error
    if not allow_custom:
        _guard_custom(graph, new)
    changes = diff(graph, new)
    if not changes:
        return Edit(copy.deepcopy(graph), {}, selected)
    return Edit(new, changes, selected)


def diff(before, after):
    """The change record that turns `before` into `after`, leaving "next" out."""
    old = {s["id"]: s for s in before["steps"]}
    new = {s["id"]: s for s in after["steps"]}
    changes = {}
    for step_id in {**old, **new}:
        was, now = old.get(step_id), new.get(step_id)
        if was is None or now is None:
            changes[step_id] = {"*": copy.deepcopy([was, now])}
            continue
        fields = {
            key: copy.deepcopy([was.get(key), now.get(key)])
            for key in {**was, **now}
            if was.get(key) != now.get(key)
        }
        if fields:
            changes[step_id] = fields
    if before["start"] != after["start"]:
        changes["start"] = {"start": [before["start"], after["start"]]}
    return changes


def _well_formed(step):
    """The button rules of the step's kind."""
    buttons = step["buttons"]
    if any(b["target"] == step["id"] for b in buttons):
        return False
    if step["kind"] == "end":
        return not buttons
    if step["kind"] in SINGLE:
        return len(buttons) == 1
    if step["kind"] == "condition":
        return sorted(b.get("value", "") for b in buttons) == ["no", "yes"]
    if step.get("select") == "many":
        ticks = [b for b in buttons if "value" in b]
        return len(buttons) - len(ticks) == 1 and not any(b["target"] for b in ticks)
    return True


def _replay(graph, changes, side, message, allow_custom):
    """Write one side of a record (0 undo, 1 redo) if the other side is what is there now."""
    new = copy.deepcopy(graph)
    steps = {s["id"]: s for s in new["steps"]}
    for name, fields in changes.items():
        if name == "start":
            values = fields["start"]
            if new["start"] != values[1 - side]:
                raise GraphError(message)
            new["start"] = values[side]
        elif "*" in fields:
            values = fields["*"]
            if steps.get(name) != values[1 - side]:
                raise GraphError(message)
            if values[side] is None:
                del steps[name]
            else:
                steps[name] = copy.deepcopy(values[side])
        else:
            step = steps.get(name)
            if step is None or any(step.get(k) != v[1 - side] for k, v in fields.items()):
                raise GraphError(message)
            for key, values in fields.items():
                if values[side] is None:
                    step.pop(key, None)
                else:
                    step[key] = copy.deepcopy(values[side])
    new["steps"] = list(steps.values())
    dangling = new["start"] not in steps or any(
        b["target"] is not None and b["target"] not in steps
        for s in new["steps"]
        for b in s["buttons"]
    )
    if dangling or not all(_well_formed(steps[n]) for n in changes if n in steps):
        raise GraphError(message)
    try:
        load_graph(new)
    except GraphFormatError as error:
        raise GraphError(message) from error
    if not allow_custom:
        _guard_custom(graph, new)
    return new


def undo(graph, changes, *, allow_custom=False):
    """The graph without that edit, or GraphError. "next" stays as it is."""
    return _replay(graph, changes, 0, CANNOT_UNDO, allow_custom)


def redo(graph, changes, *, allow_custom=False):
    """The graph with that edit again, or GraphError."""
    return _replay(graph, changes, 1, CANNOT_REDO, allow_custom)


# The canvas.


def elements(graph, selected=None, issues=()):
    """The graph as the node and edge lists Vue Flow draws.

    `issues` are those of chatengine.check; a step with one is marked "error" or "warned".
    A button with "connects" False is a tick box: draw no handle for it.
    """
    errors = {i.step for i in issues if i.level == "error"}
    warned = {i.step for i in issues} - errors
    ids = {s["id"] for s in graph["steps"]}
    nodes, edges = [], []
    for step in graph["steps"]:
        step_id, kind = step["id"], step["kind"]
        classes = [kind]
        classes += ["chosen"] if step_id == selected else []
        classes += ["error"] if step_id in errors else ["warned"] if step_id in warned else []
        quote = kind == "end" and step.get("mode") == "quote"
        heading = title(step)
        heading += " (start)" if step_id == graph["start"] else ""
        heading += " (end)" if kind == "end" else ""
        buttons = []
        for index, button in enumerate(step["buttons"]):
            connects = not _is_tick_box(step, button)
            buttons.append(
                {
                    "id": button["id"],
                    "label": button["label"],
                    "target": button["target"],
                    "connects": connects,
                    "actions": [a["type"] for a in button.get("actions", [])],
                }
            )
            if connects and button["target"] in ids:
                edges.append(
                    {
                        "id": f"{step_id}-{button['id']}",
                        "source": step_id,
                        "sourceHandle": button["id"],
                        "target": button["target"],
                        "targetHandle": "in",
                        # Right-angled lines, each button a bit further out so they stay apart.
                        "type": "smoothstep",
                        "pathOptions": {"offset": 18 + 10 * index, "borderRadius": 8},
                        "markerEnd": {"type": "arrowclosed", "color": "#5b6478"},
                        "updatable": "target",
                    }
                )
        nodes.append(
            {
                "id": step_id,
                "type": "step",
                "class": " ".join(classes),
                "position": {"x": step["x"], "y": step["y"]},
                "data": {
                    "title": heading,
                    "kind": kind,
                    "text": step["text"],
                    "buttons": buttons,
                    "actions": [a["type"] for a in step.get("actions", [])],
                    "badge": LOCKED_BADGE if quote else "",
                },
            }
        )
    return nodes, edges
