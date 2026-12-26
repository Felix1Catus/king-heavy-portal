"""The flow editor's changes and per-person undo (chatengine/edits.py, chat.md section 7)."""

import copy
from types import SimpleNamespace

import pytest

from chatengine import edits
from chatengine.edits import GraphError, apply, redo, undo
from chatengine.graph import default_flow, load_graph


@pytest.fixture
def flow():
    return default_flow()


def step(graph, step_id):
    return edits.find_step(graph, step_id)


def run(graph, op, **data):
    return apply(graph, op, data).graph


def test_apply_leaves_the_input_alone_and_records_the_change(flow):
    before = copy.deepcopy(flow)
    edit = apply(flow, "set_text", {"step": "s1", "text": "  Hello\r\nthere  "})
    assert flow == before
    assert step(edit.graph, "s1")["text"] == "Hello\nthere"
    assert edit.changes == {"s1": {"text": [step(flow, "s1")["text"], "Hello\nthere"]}}
    assert edit.selected is None


def test_an_edit_that_changes_nothing_keeps_no_record(flow):
    assert apply(flow, "set_text", {"step": "s1", "text": step(flow, "s1")["text"]}).changes == {}


def test_move_snaps_to_the_grid(flow):
    moved = run(flow, "move", moves=[{"id": "s1", "x": 411, "y": -29.6}])
    assert (step(moved, "s1")["x"], step(moved, "s1")["y"]) == (420, -20)


def test_connect_reroutes_only_that_button_and_can_remove_the_line(flow):
    moved = run(flow, "connect", step="s1", button="b2", target="s11")
    assert [b["target"] for b in step(moved, "s1")["buttons"]] == ["s2", "s11", "s11", "s20"]
    loose = run(moved, "connect", step="s1", button="b2", target="")
    assert step(loose, "s1")["buttons"][1]["target"] is None


@pytest.mark.parametrize(
    ("button", "step_id", "target"),
    [("b1", "s1", "s1"), ("b1", "s1", "s999"), ("b5", "s2", "s3")],
    ids=["self-loop", "no such step", "tick box"],
)
def test_connect_refuses(flow, button, step_id, target):
    with pytest.raises(GraphError):
        run(flow, "connect", step=step_id, button=button, target=target)


@pytest.mark.parametrize("kind", ["message", "menu", "question", "condition", "action", "end"])
def test_add_step_follows_the_button_rules(flow, kind):
    edit = apply(flow, "add_step", {"kind": kind, "x": 400, "y": 20})
    new = step(edit.graph, edit.selected)
    load_graph(edit.graph)
    assert edits._well_formed(new)
    assert edit.graph["next"] > flow["next"]
    assert (new["x"], new["y"]) != (400, 20)  # moved clear of the step already there
    assert edit.changes == {new["id"]: {"*": [None, new]}}


def test_copy_gives_new_step_button_and_action_ids(flow):
    edit = apply(flow, "copy_step", {"step": "s20"})
    source, copied = step(flow, "s20"), step(edit.graph, edit.selected)
    assert copied["id"] != source["id"]
    assert not {b["id"] for b in copied["buttons"]} & {b["id"] for b in source["buttons"]}
    assert [b["target"] for b in copied["buttons"]] == [b["target"] for b in source["buttons"]]
    assert copied["buttons"][-1]["actions"][0]["id"] != "a1"


def test_delete_step_looses_the_lines_into_it(flow):
    edit = apply(flow, "delete_step", {"step": "s3"})
    assert step(edit.graph, "s3") is None
    assert step(edit.graph, "s2")["buttons"][-1]["target"] is None
    assert edit.selected == ""
    with pytest.raises(GraphError, match="first step"):
        run(flow, "delete_step", step="s1")


def test_ids_are_never_used_twice(flow):
    added = apply(flow, "add_step", {})
    back = undo(added.graph, added.changes)
    assert back["next"] == added.graph["next"]
    assert apply(back, "add_step", {}).selected != added.selected


def test_menu_buttons(flow):
    added = run(flow, "add_button", step="s3", label="Not sure")
    new = step(added, "s3")["buttons"][-1]
    assert new["target"] is None
    assert "value" not in new
    renamed = run(added, "rename_button", step="s3", button=new["id"], label="x" * 80)
    assert step(renamed, "s3")["buttons"][-1]["label"] == "x" * 60
    valued = run(renamed, "set_value", step="s3", button=new["id"], value="maybe")
    assert step(valued, "s3")["buttons"][-1]["value"] == "maybe"
    moved = run(valued, "move_button", step="s3", button=new["id"], delta=-1)
    assert [b["id"] for b in step(moved, "s3")["buttons"]] == ["b10", new["id"], "b11"]
    removed = run(moved, "remove_button", step="s3", button=new["id"])
    assert step(removed, "s3")["buttons"] == step(flow, "s3")["buttons"]


def test_tick_box_menu_keeps_one_continue(flow):
    added = run(flow, "add_button", step="s2", label="Auger bit")
    buttons = step(added, "s2")["buttons"]
    assert buttons[-2]["value"] == "auger_bit"
    assert "value" not in buttons[-1]
    for op, data in (
        ("remove_button", {"button": "b9"}),
        ("set_value", {"button": "b9", "value": "x"}),
        ("set_value", {"button": "b5", "value": ""}),
    ):
        with pytest.raises(GraphError):
            run(flow, op, step="s2", **data)


@pytest.mark.parametrize(
    ("op", "data"),
    [
        ("add_button", {"step": "s5", "label": "More"}),
        ("remove_button", {"step": "s5", "button": "b28"}),
        ("set_value", {"step": "s5", "button": "b28", "value": "x"}),
        ("add_button", {"step": "s14", "label": "More"}),
        ("add_button", {"step": "s1", "label": "   "}),
        ("set_step", {"step": "s1", "mode": "quote"}),
        ("set_step", {"step": "s1", "kind": "poem"}),
        ("move", {"moves": [{"id": "s1", "x": "left", "y": 0}]}),
        ("move", {}),
        ("set_text", {"step": "s1", "text": 5}),
        ("undo", {}),
    ],
)
def test_refused_changes(flow, op, data):
    with pytest.raises(GraphError):
        apply(flow, op, data)


def test_changing_the_kind_reshapes_the_buttons_and_keeps_a_line(flow):
    message = run(flow, "set_step", step="s2", kind="message")
    assert step(message, "s2")["buttons"] == [{"id": "b9", "label": "Continue", "target": "s3"}]
    assert "save_as" not in step(message, "s2")
    condition = run(message, "set_step", step="s2", kind="condition")
    assert [b["value"] for b in step(condition, "s2")["buttons"]] == ["yes", "no"]
    assert step(condition, "s2")["buttons"][0]["target"] == "s3"
    end = run(condition, "set_step", step="s2", kind="end")
    assert step(end, "s2")["buttons"] == []
    assert step(end, "s2")["mode"] == "close"
    menu = run(end, "set_step", step="s2", kind="menu")
    assert len(step(menu, "s2")["buttons"]) == 1


def test_single_choice_to_tick_boxes(flow):
    many = run(flow, "set_step", step="s3", select="many")
    buttons = step(many, "s3")["buttons"]
    assert [b["target"] for b in buttons] == [None, None, "s4"]
    assert edits._well_formed(step(many, "s3"))


def test_step_settings(flow):
    graph = run(flow, "set_step", step="s5", save_as="note", optional="on")
    assert step(graph, "s5")["optional"] is True
    graph = run(graph, "set_step", step="s14", mode="close", done_text="Bye")
    assert step(graph, "s14")["mode"] == "close"
    graph = run(graph, "set_step", step="s21", kind="condition")
    graph = run(graph, "set_step", step="s21", test_var="delivery", test_op="is", test_value="x")
    assert step(graph, "s21")["test"] == {"var": "delivery", "op": "is", "value": "x"}


def test_actions_on_a_step_and_a_button(flow):
    added = apply(
        flow,
        "add_action",
        {"step": "s9", "type": "send_email", "to_kind": "role", "to_value": "manager"},
    )
    action = step(added.graph, "s9")["actions"][0]
    assert action["to"] == {"kind": "role", "value": "manager"}
    graph = run(added.graph, "set_action", step="s9", action=action["id"], subject="New\nlead")
    assert step(graph, "s9")["actions"][0]["subject"] == "New lead"
    graph = run(graph, "set_action", step="s9", action=action["id"], to_kind="all_users")
    assert step(graph, "s9")["actions"][0]["to"] == {"kind": "all_users"}
    graph = run(graph, "remove_action", step="s9", action=action["id"])
    assert "actions" not in step(graph, "s9")
    on_button = run(flow, "add_action", step="s1", button="b1", type="notify_team")
    assert step(on_button, "s1")["buttons"][0]["actions"][0]["type"] == "notify_team"


def test_only_an_admin_adds_changes_or_copies_a_custom_recipient(flow):
    data = {
        "step": "s9",
        "type": "send_email",
        "to": {"kind": "custom", "value": "a@example.com"},
    }
    with pytest.raises(GraphError, match="Admin"):
        apply(flow, "add_action", data)
    added = apply(flow, "add_action", data, allow_custom=True)
    action = step(added.graph, "s9")["actions"][0]["id"]
    for op, more in (
        ("set_action", {"action": action, "body": "hi"}),
        ("set_action", {"action": action, "to_kind": "all_users"}),
        ("copy_step", {}),
    ):
        with pytest.raises(GraphError, match="Admin"):
            run(added.graph, op, step="s9", **more)
    # Wording around it and removing it stay open to a Manager, but undo cannot bring it back.
    run(added.graph, "set_text", step="s9", text="Your number?")
    removed = apply(added.graph, "remove_action", {"step": "s9", "action": action})
    with pytest.raises(GraphError, match="Admin"):
        undo(removed.graph, removed.changes)


def test_one_persons_undo_keeps_the_others_edit(flow):
    a = apply(flow, "set_text", {"step": "s1", "text": "From A"})
    b = apply(a.graph, "set_text", {"step": "s3", "text": "From B"})
    after_undo = undo(b.graph, a.changes)
    assert step(after_undo, "s1")["text"] == step(flow, "s1")["text"]
    assert step(after_undo, "s3")["text"] == "From B"
    again = redo(after_undo, a.changes)
    assert again == b.graph


def test_another_field_of_the_same_step_is_also_kept(flow):
    a = apply(flow, "set_text", {"step": "s1", "text": "From A"})
    b = apply(a.graph, "move", {"moves": [{"id": "s1", "x": 0, "y": 0}]})
    after = undo(b.graph, a.changes)
    assert step(after, "s1")["x"] == 0


def test_undo_is_refused_once_someone_changed_the_same_thing(flow):
    a = apply(flow, "set_text", {"step": "s1", "text": "From A"})
    b = apply(a.graph, "set_text", {"step": "s1", "text": "From B"})
    with pytest.raises(GraphError, match=edits.CANNOT_UNDO):
        undo(b.graph, a.changes)
    undone = undo(a.graph, a.changes)
    changed = run(undone, "set_text", step="s1", text="From B")
    with pytest.raises(GraphError, match=edits.CANNOT_REDO):
        redo(changed, a.changes)


def test_undo_never_leaves_a_line_into_nothing(flow):
    a = apply(flow, "add_step", {"kind": "end"})
    b = apply(a.graph, "connect", {"step": "s1", "button": "b1", "target": a.selected})
    with pytest.raises(GraphError):
        undo(b.graph, a.changes)
    # And a line cannot be restored to a step that has since been deleted.
    a = apply(flow, "connect", {"step": "s1", "button": "b4", "target": "s22"})
    b = apply(a.graph, "delete_step", {"step": "s20"})
    with pytest.raises(GraphError):
        undo(b.graph, a.changes)


@pytest.mark.parametrize(
    ("op", "data"),
    [
        ("move", {"moves": [{"id": "s1", "x": 0, "y": 0}]}),
        ("connect", {"step": "s1", "button": "b1", "target": "s3"}),
        ("add_step", {"kind": "question"}),
        ("copy_step", {"step": "s20"}),
        ("delete_step", {"step": "s3"}),
        ("set_step", {"step": "s2", "kind": "end"}),
        ("add_button", {"step": "s1", "label": "More"}),
        ("remove_button", {"step": "s1", "button": "b4"}),
        ("add_action", {"step": "s1", "type": "handover"}),
    ],
)
def test_undo_then_redo_is_exact(flow, op, data):
    edit = apply(flow, op, data)
    back = undo(edit.graph, edit.changes)
    by_id = {s["id"]: s for s in flow["steps"]}
    assert {s["id"]: s for s in back["steps"]} == by_id
    again = redo(back, edit.changes)
    assert {s["id"]: s for s in again["steps"]} == {s["id"]: s for s in edit.graph["steps"]}


def test_elements(flow):
    issues = [
        SimpleNamespace(level="error", step="s3"),
        SimpleNamespace(level="warning", step="s3"),
        SimpleNamespace(level="warning", step="s4"),
    ]
    nodes, edges = edits.elements(flow, "s1", issues)
    by_id = {n["id"]: n for n in nodes}
    assert by_id["s1"]["class"] == "menu chosen"
    assert by_id["s1"]["data"]["title"] == "Step 1 (start)"
    assert by_id["s3"]["class"] == "menu error"
    assert by_id["s4"]["class"] == "menu warned"
    assert by_id["s14"]["data"]["badge"] == edits.LOCKED_BADGE
    assert [b["connects"] for b in by_id["s2"]["data"]["buttons"]] == [False] * 4 + [True]
    assert [e["id"] for e in edges if e["source"] == "s2"] == ["s2-b9"]
    assert {e["targetHandle"] for e in edges} == {"in"}
