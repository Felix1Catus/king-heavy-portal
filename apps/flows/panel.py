"""The side panel of the editor in plain English (chat.md section 7): what flows/panel.html shows.

Reads only. A value the chart holds that is no longer on offer (a switched-off machine, a person
who left) stays in its list, marked, so that a list never shows something the chart does not say.
"""

from apps.accounts.models import User
from apps.accounts.roles import ROLE_NAMES
from apps.messaging.models import Template
from chatengine import edits
from chatengine.check import MENU_SAVES, QUESTION_SAVES
from chatengine.graph import KINDS, RECIPIENTS, SAVE_AS

from . import service

KIND_NAMES = {
    "menu": "Buttons to choose from",
    "question": "Question the visitor types an answer to",
    "message": "Message, then carry on",
    "condition": "Yes or no fork (hidden from visitors)",
    "action": "Alert or save (hidden from visitors)",
    "end": "End of the chat",
}
MENU_NAMES = {
    "": "nothing",
    "machine": "the machine",
    "attachments": "the attachments",
    "operator": "operator wanted (yes or no)",
    "delivery": "delivery or pickup",
    "note": "a note for the team",
}
ANSWER_NAMES = {
    "machine": "machine",
    "attachments": "attachments",
    "operator": "operator wanted",
    "delivery": "delivery or pickup",
    "zip": "ZIP code",
    "start_at": "start date and time",
    "return_at": "return date and time",
    "name": "name",
    "phone": "phone number",
    "email": "email address",
    "note": "note (any text)",
}
CHOICE_NAMES = {
    "operator": [("yes", "Yes, with an operator"), ("no", "No, machine only")],
    "delivery": [("delivery", "Delivery"), ("pickup", "Pickup")],
}
OPS = {"is": "is", "is_not": "is not", "includes": "includes", "is_set": "has been given"}
ACTION_NAMES = {
    "send_email": "Send an email",
    "send_sms": "Send a text message",
    "notify_team": "Alert the team (ready-made email)",
    "create_lead": "Save as a lead",
    "handover": "Hand over to a person",
}
TO_NAMES = {
    "all_users": "everyone on the team",
    "role": "everyone with one role",
    "user": "one person",
    "main_number": "the main alert number",
    "visitor": "the customer",
    "custom": "an address I type in",
}
# The problems that belong beside an action's own fields.
ACTION_ISSUES = (
    "no_recipient",
    "inactive_user",
    "empty_recipient",
    "empty_subject",
    "empty_body",
    "unknown_field",
    "visitor_not_allowed",
    "visitor_needs_template",
    "action_never_runs",
    "alert_before_details",
    "long_sms",
)
FIELDS = "{name} {phone} {machine} {attachments} {zip} {start} {end} {lead_link}"


def _options(pairs, current, gone="no longer on offer"):
    """(value, label, chosen) for a list, keeping a current value that is not among them."""
    pairs = list(pairs)
    if current and all(value != current for value, _ in pairs):
        pairs.append((current, f"{current} ({gone})"))
    return [(value, label, value == (current or "")) for value, label in pairs]


def _named(graph):
    """(id, "Step 3: its first words") of every step."""
    found = []
    for step in graph["steps"]:
        words = " ".join(step["text"].split())
        if len(words) > 34:
            words = words[:33].rstrip() + "…"
        found.append((step["id"], f"{edits.title(step)}: {words or '(no wording)'}"))
    return found


class _Lists:
    """What the actions of one panel choose from, read once."""

    def __init__(self, can_custom, found):
        self.can_custom = can_custom
        self.found = [i for i in found if i.code in ACTION_ISSUES]  # of this step
        self.users = [
            (str(u.pk), service.display_name(u))
            for u in User.objects.filter(is_active=True, is_staff=True).order_by("email")
        ]
        self.templates = list(
            Template.objects.filter(category=Template.Category.VISITOR).order_by("name")
        )

    def action(self, action, quote_step):
        kind_of = action["type"]
        to = action.get("to") or {}
        kind, value = to.get("kind", ""), str(to.get("value", ""))
        writes = kind_of in edits.WRITES
        offered = [
            r
            for r in RECIPIENTS
            if (r != "main_number" or kind_of == "send_sms")
            and (r != "visitor" or (quote_step and kind_of != "notify_team"))
            and (r != "custom" or self.can_custom)
        ]
        choices = [("", "choose who gets it")] if kind_of != "notify_team" else []
        if kind_of == "notify_team":
            choices = [("", "everyone on the team (usual)")]
        choices += [(r, TO_NAMES[r]) for r in offered]
        found = {
            "id": action["id"],
            "name": ACTION_NAMES[kind_of],
            "writes": writes,
            "to": _options(choices, kind, "only an Admin can change this"),
            "value": value,
            "locked": kind == "custom" and not self.can_custom,
            "subject": action.get("subject", ""),
            "body": action.get("body", ""),
            "has_subject": writes and kind_of != "send_sms" and kind != "visitor",
            "has_body": writes and kind != "visitor",
        }
        if kind == "role":
            found["who"] = _options([("", "choose a role"), *((r, r) for r in ROLE_NAMES)], value)
        elif kind == "user":
            found["who"] = _options(
                [("", "choose a person"), *self.users], value, "not an active user"
            )
        elif kind == "custom" and self.can_custom:
            found["typed"] = "Phone number" if kind_of == "send_sms" else "Email address"
        elif kind == "visitor":
            channel = "sms" if kind_of == "send_sms" else "email"
            found["templates"] = _options(
                [("", "choose a ready-made message")]
                + [(str(t.pk), t.name) for t in self.templates if t.channel == channel],
                str(action.get("template", "")),
            )
        return found

    def block(self, holder, button, title, quote_step=False):
        """The actions of one step or button, and what can be added to it."""
        return {
            "button": button,
            "title": title,
            "issues": [i for i in self.found if (i.button or "") == button],
            "actions": [self.action(a, quote_step) for a in holder.get("actions", [])],
            "types": [(t, ACTION_NAMES[t]) for t in ACTION_NAMES],  # the usual ones first,
        }


def context(graph, step, cat, found, can_custom):
    if not step:
        return {"step": None, "steps": _named(graph)}
    kind, save_as = step["kind"], step.get("save_as", "")
    quote = kind == "end" and step.get("mode") != "close"
    many = kind == "menu" and step.get("select") == "many"
    lists = _Lists(can_custom, [i for i in found if i.step == step["id"]])
    machines = sorted(cat.machines.items(), key=lambda m: m[1])
    attachments = sorted(cat.attachments.items(), key=lambda a: a[1])
    values = {"machine": machines, "attachments": attachments, **CHOICE_NAMES}
    others = [(sid, name) for sid, name in _named(graph) if sid != step["id"]]

    buttons = []
    for button in step["buttons"]:
        tick = many and "value" in button
        value = button.get("value", "")
        item = {
            "id": button["id"],
            "label": button["label"],
            "value": value,
            "tick": tick,
            "onward": many and not tick,
            "targets": _options(
                [("", "nowhere yet"), *others], button["target"] or "", "deleted step"
            ),
        }
        if kind == "menu" and save_as in values and not item["onward"]:
            item["saves"] = _options([("", "nothing"), *values[save_as]], value)
        elif kind == "menu" and save_as == "note":
            item["typed_value"] = True
        if kind == "menu" and not tick:
            item["block"] = lists.block(button, button["id"], "When this button is pressed, also")
        elif button.get("actions"):
            item["block"] = lists.block(button, button["id"], "When this button is pressed, also")
        buttons.append(item)

    data = {
        "step": step,
        "title": edits.title(step),
        "is_start": step["id"] == graph["start"],
        "issues": [i for i in found if i.step == step["id"]],
        "kinds": _options([(k, KIND_NAMES[k]) for k in KINDS], kind),
        "quote": quote,
        "many": many,
        "buttons": buttons,
        "fields": FIELDS,
    }
    title = {
        "action": "When the chat gets here, do this",
        "end": "When the chat gets here, also",
    }.get(kind, "When the chat gets to this step, also")
    if quote:
        title = "When the customer sends the request, also"
    data["block"] = lists.block(step, "", title, quote)

    if kind == "menu":
        data["save_as"] = _options([(v or "", MENU_NAMES[v or ""]) for v in MENU_SAVES], save_as)
        data["machine_menu"] = save_as == "machine"
        if save_as == "attachments" or many:
            data["select"] = _options(
                [("one", "Pick one button"), ("many", "Tick several, then Continue")],
                step.get("select", "one"),
            )
    elif kind == "question":
        data["save_as"] = _options([(v, ANSWER_NAMES[v]) for v in QUESTION_SAVES], save_as)
        data["optional"] = _options(
            [("false", "No, they must answer"), ("true", "Yes, show a Skip button")],
            "true" if step.get("optional") else "false",
        )
    elif kind == "condition":
        test = step.get("test", {})
        var, op = test.get("var", ""), test.get("op", "")
        data["test_var"] = _options([(v, ANSWER_NAMES[v]) for v in SAVE_AS], var)
        data["test_op"] = _options(OPS.items(), op)
        if op != "is_set" and var in values:
            data["test_value"] = _options([("", "choose one"), *values[var]], test.get("value", ""))
    elif kind == "end":
        data["mode"] = _options(
            [("quote", "Take a quote request"), ("close", "Just say goodbye")],
            step.get("mode", "quote"),
        )
    return data
