"""The publish rules (chat.md section 8): what is wrong with a chart, in words its editor knows.

An error blocks publishing; a warning does not. Pure: the caller says who can receive messages.
The walk follows engine.py, keeping only what changes where a chat can go.
"""

import re
from collections import deque
from dataclasses import dataclass, field
from itertools import combinations

from apps.core import normalize

from .edits import NEW_TEXT
from .engine import MAX_HOPS, RUNS, offered
from .graph import GraphFormatError, load_graph
from .types import Graph

ERROR, WARNING = "error", "warning"
MAX_STATES = 20_000
MAX_LABEL = 25  # a longer button label gets a warning

# The fields of apps/messaging/render.py, which this package may not import. A test compares them.
FIELDS = (
    "first_name",
    "name",
    "phone",
    "machine",
    "attachments",
    "zip",
    "start",
    "end",
    "operator",
    "delivery",
    "lead_link",
    "email",
    "notes",
    "source",
)
_PERSONAL = ("{name", "{first_name", "{phone")  # fields that are empty until asked
_FIELD = re.compile(r"\{([a-z_]+)(?:\|[^{}|]*)?\}")
# The alphabet of apps/messaging/segments.py, for the same reason.
GSM7 = frozenset(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXTENDED = frozenset("\f^{}\\[~]|€")

QUIET = ("message", "condition", "action")  # steps that never wait for the visitor
ANSWERS = {  # what an answer is called in a message
    "machine": "the machine",
    "attachments": "the attachments",
    "operator": "whether they need an operator",
    "delivery": "delivery or pickup",
    "zip": "the ZIP code",
    "start_at": "the start date",
    "return_at": "the return date",
    "name": "their name",
    "phone": "their phone number",
    "email": "their email address",
    "note": "the note",
}
MENU_SAVES = (None, "machine", "attachments", "operator", "delivery", "note")
QUESTION_SAVES = ("zip", "start_at", "return_at", "name", "phone", "email", "note")
CHOICES = {"operator": ("yes", "no"), "delivery": ("delivery", "pickup")}


@dataclass(frozen=True)
class Issue:
    level: str  # error or warning
    code: str
    step: str | None  # step id to highlight; None for the chart as a whole
    button: str | None
    message: str


@dataclass(frozen=True)
class Template:
    """An Admin-made message template of category visitor."""

    channel: str  # email or sms
    body: str = ""


@dataclass(frozen=True)
class Team:
    """Who and what an action can send to. Only active staff accounts belong here."""

    users: frozenset[str] = frozenset()  # str(user.pk) and the email of each
    roles: dict[str, int] = field(default_factory=dict)  # role name to its active staff
    main_number: str = ""  # the main alert number, if a text can go to it
    templates: dict[str, Template] = field(default_factory=dict)  # str(template.pk)


def check(graph, cat, users):
    """Every Issue with the flow, errors first. `graph` is a Graph or plain flow data."""
    found = _Check(cat, users)
    if not isinstance(graph, Graph):
        graph = found.load(graph)
    if graph is not None:
        found.run(graph)
    return sorted(dict.fromkeys(found.issues), key=lambda i: i.level != ERROR)


def _short(text, words=6, most=40):
    parts = str(text).split()
    short = " ".join(parts[:words])[:most].rstrip()
    return short + "…" if parts and short != " ".join(parts) else short


def _name(step):
    """A step as its editor knows it: by its first words."""
    short = _short(step.text)
    return f"'{short}'" if short else f"the {step.kind} step with no wording"


def _capital(text):
    return text[0].upper() + text[1:]


def _list(words):
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _reach(lines, sid):
    """Everything the lines out of `sid` lead to."""
    seen, todo = set(), list(lines[sid])
    while todo:
        at = todo.pop()
        if at not in seen:
            seen.add(at)
            todo += lines[at]
    return seen


def _person(actions):
    return any(a.type == "handover" for a in actions)


def _quote_end(step):
    return step.kind == "end" and step.mode != "close"


def _one_segment(text):
    if all(c in GSM7 or c in GSM7_EXTENDED for c in text):
        return sum(2 if c in GSM7_EXTENDED else 1 for c in text) <= 160
    return len(text.encode("utf-16-le", "replace")) // 2 <= 70


def _shown_buttons(step):
    """The buttons whose label a visitor reads."""
    return step.buttons if step.kind in ("menu", "question") else ()


class _Check:
    def __init__(self, cat, team):
        self.cat, self.team = cat, team
        self.issues = []

    def error(self, code, message, step=None, button=None):
        self.issues.append(Issue(ERROR, code, step and step.id, button and button.id, message))

    def warn(self, code, message, step=None, button=None):
        self.issues.append(Issue(WARNING, code, step and step.id, button and button.id, message))

    def load(self, raw):
        """The Graph of plain data, or None. An empty label is reported as itself."""
        empty = set()
        try:
            steps = []
            for step in raw["steps"]:
                buttons = []
                for button in step["buttons"]:
                    if button["label"] == "":
                        empty.add(button["id"])
                        button = {**button, "label": " "}
                    buttons.append(button)
                steps.append({**step, "buttons": buttons})
            raw = {**raw, "steps": steps}
        except (KeyError, TypeError):
            pass  # load_graph says what is wrong
        try:
            return load_graph(raw)
        except (GraphFormatError, KeyError, TypeError) as problem:
            self.error(
                "format",
                "The chart is damaged and cannot be published. Undo your last change. "
                f"(Detail for support: {problem})",
            )
            return None

    def run(self, graph):
        self.graph = graph
        self.ids()
        for step in graph.steps.values():
            self.shape(step)
            self.lines(step)
            self.wording(step)
            self.codes(step)
            self.actions(step)
        looping = self.silent_loops()
        self.long_chains(looping)
        self.no_machine()
        self.walk(looping)

    # Rule 1: the format.

    def ids(self):
        seen = set()
        for step in self.graph.steps.values():
            for button in step.buttons:
                for item in (button, *button.actions):
                    if item.id in seen:
                        self.twice(step)
                    seen.add(item.id)
            for action in step.actions:
                if action.id in seen:
                    self.twice(step)
                seen.add(action.id)

    def twice(self, step):
        self.error(
            "format",
            f"Two things on {_name(step)} share one internal number. Delete that step and add "
            "it again.",
            step,
        )

    def shape(self, step):
        def bad(message):
            self.error("format", message, step)

        where, count = _name(step), len(step.buttons)
        if step.kind in ("message", "action", "question") and count != 1:
            bad(f"{_capital(where)} needs exactly one button, and has {count}.")
        elif step.kind == "condition" and sorted(str(b.value) for b in step.buttons) != [
            "no",
            "yes",
        ]:
            bad(f"{_capital(where)} needs one Yes way and one No way.")
        elif step.kind == "end" and count:
            bad(f"{_capital(where)} ends the chat, so it cannot have buttons.")
        elif step.kind == "menu" and not count:
            bad(f"{_capital(where)} has no buttons. Add one.")
        if step.kind == "menu":
            if step.save_as not in MENU_SAVES:
                bad(f"{_capital(where)} is a menu, so it cannot save {ANSWERS[step.save_as]}.")
            if step.select == "many":
                if step.save_as != "attachments":
                    bad(f"Only the attachments menu can have tick boxes. Change {where}.")
                elif sum(b.value is None for b in step.buttons) != 1:
                    bad(f"{_capital(where)} needs tick boxes and exactly one Continue button.")
            for button in step.buttons:
                allowed = CHOICES.get(step.save_as)
                if allowed and button.value is not None and button.value not in allowed:
                    bad(
                        f"The '{_short(button.label)}' button on {where} saves "
                        f"'{button.value}'. It can only save {' or '.join(allowed)}."
                    )
        if step.kind == "question" and step.save_as not in QUESTION_SAVES:
            bad(f"{_capital(where)} does not say what kind of answer it asks for. Choose one.")
        if step.kind == "condition":
            self.test_shape(step, bad)

    def test_shape(self, step, bad):
        where, test = _name(step), step.test
        if test is None or test.var not in ANSWERS:
            bad(f"{_capital(where)} does not say which answer to look at. Choose one.")
            return
        answer = ANSWERS[test.var]
        if test.op == "includes" and test.var != "attachments":
            bad(f"{_capital(where)}: 'includes' only works on the attachments.")
        elif test.op in ("is", "is_not") and test.var not in ("machine", *CHOICES):
            bad(
                f"{_capital(where)} compares {answer} with a fixed value, which does not work. "
                "Check only whether it was given."
                if test.var != "attachments"
                else f"{_capital(where)}: use 'includes' to look for an attachment."
            )
        elif test.op != "is_set" and not test.value:
            bad(f"{_capital(where)} does not say what to compare {answer} with.")
        elif test.op != "is_set" and test.var in CHOICES and test.value not in CHOICES[test.var]:
            bad(f"{_capital(where)} can only compare {answer} with {_list(CHOICES[test.var])}.")

    # Rule 2: every line goes to another step.

    def lines(self, step):
        for button in step.buttons:
            if step.kind == "condition":
                what = f"The {'Yes' if button.value == 'yes' else 'No'} way out of {_name(step)}"
            elif step.kind in ("message", "action"):
                what = f"The line from {_name(step)}"
            else:
                what = f"The '{_short(button.label)}' button on {_name(step)}"
            if step.kind == "menu" and step.select == "many" and button.value is not None:
                if button.target is not None:
                    self.error(
                        "format",
                        f"{what} is a tick box, so it cannot have its own line. Remove the line.",
                        step,
                        button,
                    )
            elif button.target is None:
                self.error("no_target", f"{what} goes nowhere. Connect it to a step.", step, button)
            elif button.target not in self.graph.steps:
                self.error(
                    "bad_target",
                    f"{what} goes to a step that was deleted. Connect it again.",
                    step,
                    button,
                )
            elif button.target == step.id:
                self.error(
                    "self_target",
                    f"{what} goes back to the same step. Connect it to another one.",
                    step,
                    button,
                )

    # Rule 3, and the warnings about wording.

    def wording(self, step):
        shown = step.kind in ("message", "menu", "question") or (
            step.kind == "end" and step.mode == "close"
        )
        if shown and not step.text.strip():
            self.error(
                "empty_text",
                f"A {step.kind} step has no wording, so the customer would see nothing. "
                "Write what it should say.",
                step,
            )
        placeholder = NEW_TEXT.get(step.kind) if step.kind != "end" else None
        if shown and step.text.strip() == placeholder:
            self.warn(
                "starting_wording",
                f"A step still says '{placeholder}', the wording it started with. "
                "Write what the customer should read.",
                step,
            )
        labels = set()
        for button in _shown_buttons(step):
            label = button.label.strip()
            if not label:
                self.error(
                    "empty_label",
                    f"A button on {_name(step)} has no words on it. Give it a label.",
                    step,
                    button,
                )
                continue
            if label.casefold() in labels:
                self.error(
                    "duplicate_label",
                    f"Two buttons on {_name(step)} both say '{_short(label)}'. Rename one.",
                    step,
                    button,
                )
            labels.add(label.casefold())
            if len(label) > MAX_LABEL:
                self.warn(
                    "long_label",
                    f"The '{_short(label)}' button on {_name(step)} is long and may not fit on a "
                    f"phone. Try {MAX_LABEL} characters or fewer.",
                    step,
                    button,
                )
        texts = [step.text] if shown else []
        if _quote_end(step):
            texts.append(step.done_text)
        texts += [b.label for b in _shown_buttons(step)]
        if any("$" in text or "available" in text.casefold() for text in texts):
            self.warn(
                "price_wording",
                f"{_capital(_name(step))} mentions a price or says something is available. "
                "Customers may read that as a promise.",
                step,
            )

    # Rule 7, the codes themselves.

    def codes(self, step):
        known = {"machine": self.cat.machines, "attachments": self.cat.attachments}
        if step.kind == "menu" and step.save_as in known:
            for button in step.buttons:
                if button.value is not None and button.value not in known[step.save_as]:
                    self.unknown(step.save_as, button.value, step, button)
        test = step.test
        if step.kind == "condition" and test and test.op != "is_set" and test.var in known:
            if test.value and test.value not in known[test.var]:
                self.unknown(test.var, test.value, step)

    def unknown(self, what, code, step, button=None):
        thing = "machine" if what == "machine" else "attachment"
        where = f"The '{_short(button.label)}' button on {_name(step)}" if button else None
        self.error(
            f"unknown_{thing}",
            f"{where or _capital(_name(step))} uses the {thing} '{code}', which is not in the "
            "equipment list or is switched off. Choose another, or switch it on.",
            step,
            button,
        )

    # Rule 9: actions.

    def actions(self, step):
        for action in step.actions:
            self.action(action, step, None)
        for button in step.buttons:
            tick = step.kind == "menu" and step.select == "many" and button.value is not None
            for action in button.actions:
                if tick:
                    self.error(
                        "action_never_runs",
                        f"An action on the '{_short(button.label)}' tick box on {_name(step)} "
                        "would never happen. Put it on the Continue button.",
                        step,
                        button,
                    )
                self.action(action, step, button)

    def action(self, action, step, button):
        where = f"on {_name(step)}"
        if button is not None:
            where = f"on the '{_short(button.label)}' button {where}"

        def error(code, message):
            self.error(code, message, step, button)

        if action.type == "handover" and button is None and _quote_end(step):
            error(
                "action_never_runs",
                f"'Talk to a person' {where} would never happen. Remove it.",
            )
        if action.type not in RUNS:
            return
        what = {"send_email": "email", "send_sms": "text", "notify_team": "team alert"}[action.type]
        this = f"The {what} {where}"
        # A team alert has its own recipient and wording when it is given none (actions.py).
        team_alert = action.type == "notify_team"
        to = action.to or ({"kind": "all_users"} if team_alert else {})
        kind, value = to.get("kind"), str(to.get("value", "")).strip()
        if kind == "visitor":
            self.to_visitor(action, step, button, this, error)
            return
        if kind == "all_users":
            if not self.team.users:
                error("no_recipient", f"{this} has nobody to go to: there are no active users.")
        elif kind == "role":
            staff = {name.casefold(): count for name, count in self.team.roles.items()}
            if value.casefold() not in staff:
                error("no_recipient", f"{this} has no one chosen to receive it. Choose a role.")
            elif not staff[value.casefold()]:
                self.warn(
                    "empty_recipient",
                    f"{this} goes to the role {value}, which has no active users.",
                    step,
                    button,
                )
        elif kind == "user":
            if not value:
                error("no_recipient", f"{this} has no one chosen to receive it.")
            elif value not in self.team.users:
                error(
                    "inactive_user",
                    f"{this} goes to a person who is no longer an active user. Choose another.",
                )
        elif kind == "main_number":
            if action.type != "send_sms":
                error("no_recipient", f"{this} cannot go to a phone number. Choose a person.")
            elif not self.team.main_number:
                self.warn(
                    "empty_recipient",
                    f"{this} goes to the main alert number, which is not set.",
                    step,
                    button,
                )
        elif kind == "custom":
            read = normalize.phone if action.type == "send_sms" else normalize.email
            if not value or not read(value):
                wanted = "phone number" if action.type == "send_sms" else "email address"
                error("no_recipient", f"{this} needs a valid {wanted} to go to.")
        else:
            error("no_recipient", f"{this} has no one chosen to receive it.")
        if team_alert:
            for text, part in ((action.subject, "subject"), (action.body, "message")):
                if text.strip():
                    self.merge(text, part, "empty_body", this, error)
            return
        if action.type != "send_sms":
            self.merge(action.subject, "subject", "empty_subject", this, error)
        self.merge(action.body, "message", "empty_body", this, error)
        if action.type == "send_sms":
            self.long_sms(action.body, this, step, button)

    def to_visitor(self, action, step, button, this, error):
        if button is not None or not _quote_end(step) or action.type == "notify_team":
            error(
                "visitor_not_allowed",
                f"{this} goes to the customer. That is only allowed after they send a quote "
                "request, so move it to the last quote step.",
            )
            return
        channel = "sms" if action.type == "send_sms" else "email"
        template = self.team.templates.get(action.template)
        # Wording left on the action is never sent: only the template is.
        if template is None or template.channel != channel:
            error(
                "visitor_needs_template",
                f"{this} goes to the customer, so it must use one of the ready-made customer "
                "templates. Choose one.",
            )
        elif channel == "sms":
            self.long_sms(template.body, this, step, button)

    def merge(self, text, part, empty_code, this, error):
        if not text.strip():
            error(empty_code, f"{this} has an empty {part}. Write one.")
            return
        unknown = [name for name in _FIELD.findall(text) if name not in FIELDS]
        for name in unknown:
            error("unknown_field", f"{this} uses {{{name}}}, which is not a fill-in field.")
        if not unknown and re.search(r"[{}]", _FIELD.sub("", text)):
            error("unknown_field", f"{this} has a curly bracket that is not a fill-in field.")

    def long_sms(self, body, this, step, button):
        if not _one_segment(body):
            self.warn(
                "long_sms",
                f"{this} is too long for one text message, so it costs more. Shorten it.",
                step,
                button,
            )

    # Rule 5: a circle that never stops to ask anything.

    def silent_loops(self):
        steps = self.graph.steps
        quiet = {s.id for s in steps.values() if s.kind in QUIET and not _person(s.actions)}
        lines = {
            sid: [
                b.target
                for b in steps[sid].buttons
                if b.target in quiet and b.target != sid and not _person(b.actions)
            ]
            for sid in quiet
        }

        reached = {sid: _reach(lines, sid) for sid in quiet}
        looping = set()
        for sid in steps:
            if sid in looping or sid not in reached or sid not in reached[sid]:
                continue
            circle = {other for other in reached[sid] if sid in reached[other]}
            looping |= circle
            self.error(
                "silent_loop",
                f"{_capital(_name(steps[sid]))} is part of a circle that never stops to ask the "
                "customer anything. Break one of its lines.",
                steps[sid],
            )
        return looping

    def long_chains(self, looping):
        """The engine hands over to a person after MAX_HOPS steps that ask nothing."""
        steps = self.graph.steps
        quiet = {
            s.id
            for s in steps.values()
            if s.kind in QUIET and s.id not in looping and not _person(s.actions)
        }
        longest = {}

        def length(sid):
            if sid not in longest:
                longest[sid] = 1  # a loop is reported by itself and must not recurse here
                longest[sid] = 1 + max(
                    (
                        length(b.target)
                        for b in steps[sid].buttons
                        if b.target in quiet and b.target != sid and not _person(b.actions)
                    ),
                    default=0,
                )
            return longest[sid]

        for sid in steps:
            # The step that waits for the visitor is one of the MAX_HOPS too.
            if sid in quiet and length(sid) >= MAX_HOPS:
                self.error(
                    "too_many_steps",
                    f"{_capital(_name(steps[sid]))} starts more than {MAX_HOPS - 1} steps in a "
                    "row that ask the customer nothing, so the chat would give up and offer a "
                    "person instead. Join some of the messages.",
                    steps[sid],
                )
                return

    def no_machine(self):
        """A button under "which machine?" that saves none and still leads to a quote."""
        steps = self.graph.steps

        def asks(step):
            return step.kind == "menu" and step.save_as == "machine"

        def reaches_quote(target):
            seen, todo = set(), [target]
            while todo:
                sid = todo.pop()
                if sid in seen or sid not in steps or asks(steps[sid]):
                    continue
                seen.add(sid)
                if _quote_end(steps[sid]):
                    return True
                todo += [b.target for b in steps[sid].buttons if not _person(b.actions)]
            return False

        for step in filter(asks, steps.values()):
            for button in step.buttons:
                if button.value is None and reaches_quote(button.target):
                    self.warn(
                        "no_machine_saved",
                        f"The '{_short(button.label)}' button on {_name(step)} does not save a "
                        "machine, so those requests arrive as 'machine not chosen'. Choose one "
                        "under Saves. A new machine is added under Machines first.",
                        step,
                        button,
                    )

    # Rules 4, 6, 7 and 8 need the paths a visitor can take.

    def walk(self, looping):
        """Visit every (step, what was asked, what is answered) a chat can be in."""
        graph = self.graph
        start = (graph.start, frozenset(), frozenset())
        seen, todo = {start}, deque([start])
        links, exits, stuck = {}, set(), set()
        machines = {}  # attachment menu to the machines it is reached with
        while todo:
            state = todo.popleft()
            sid, asked, values = state
            out, leaves = self.onward(graph.steps[sid], asked, dict(values), machines)
            if leaves:
                exits.add(state)
            elif not out:
                stuck.add(state)
            links[state] = out
            for new in out:
                if new not in seen:
                    if len(seen) >= MAX_STATES:
                        self.error(
                            "too_big",
                            "The chart has too many possible paths to check. Make it simpler.",
                        )
                        return
                    seen.add(new)
                    todo.append(new)
        visited = {state[0] for state in seen}
        self.traps(seen, links, exits, stuck, looping)
        self.attachment_menus(machines)
        if not any(_quote_end(graph.steps[sid]) for sid in visited):
            self.error(
                "no_quote_end",
                "No customer can ever send a quote request. Connect the chat to a quote step.",
            )
        # A line under "Talk to a person" is never followed, so its end is not meant to be seen.
        parked = {b.target for s in graph.steps.values() for b in s.buttons if _person(b.actions)}
        for step in graph.steps.values():
            if step.id not in visited and not (step.id in parked and step.kind == "end"):
                self.warn(
                    "unreachable",
                    f"No customer can ever get to {_name(step)}. Connect a button to it or "
                    "delete it.",
                    step,
                )

    def onward(self, step, asked, values, machines):
        """The states after this step, and whether the chat can finish from here."""
        out, leaves = [], False

        def follow(button, asked=asked, values=values):
            nonlocal leaves
            target = button.target
            # A broken line is reported by itself, so it is not also called a dead end.
            if _person(button.actions) or target not in self.graph.steps or target == step.id:
                leaves = True
            else:
                out.append((target, asked, frozenset(values.items())))

        if _quote_end(step):
            self.quote_end(step, values)
            return out, True
        self.early_alerts(step, values)
        if step.kind == "end" or _person(step.actions):
            return out, True
        if step.kind == "menu":
            self.menu(step, asked, values, machines, follow)
        elif step.kind == "question":
            key = step.save_as or "note"
            if key == "return_at" and "start_at" not in values:
                self.error(
                    "return_before_start",
                    f"{_capital(_name(step))} can be reached before the start date was asked. "
                    "Ask for the start date first.",
                    step,
                )
            for button in step.buttons[:1]:
                follow(button, asked | {key}, {**values, key: values.get(key, True)})
                if step.optional:
                    without = {k: v for k, v in values.items() if k != key}
                    follow(button, asked | {key}, without)
        elif step.kind == "condition":
            wanted = self.answer_to(step, asked, values)
            ways = [b for b in step.buttons if b.value in wanted]
            for button in ways:
                follow(button)
            if len(ways) < len(wanted):
                leaves = True  # a missing way is reported by itself
        else:
            for button in step.buttons[:1]:
                follow(button)
        return out, leaves

    def menu(self, step, asked, values, machines, follow):
        key = step.save_as
        if key is None:
            for button in step.buttons:
                follow(button)
            return
        asked = asked | {key}
        if key == "attachments":
            machine = values.get("machine")
            machines.setdefault(step.id, set()).add(machine)
            takes = offered(self.cat, machine)
        if key == "attachments" and step.select == "many":
            boxes = [b.value for b in step.buttons if b.value is not None and b.value in takes]
            looked_at = sorted(
                {
                    s.test.value
                    for s in self.graph.steps.values()
                    if s.test and s.test.op == "includes" and s.test.value in boxes
                }
            )
            ticked = [None]  # nothing ticked
            for size in range(len(looked_at) + 1):
                for some in combinations(looked_at, size):
                    if some or len(set(boxes)) > len(looked_at):
                        ticked.append(frozenset(some))
            for button in (b for b in step.buttons if b.value is None):
                for some in ticked:
                    new = {k: v for k, v in values.items() if k != key}
                    if some is not None:
                        new[key] = some
                    follow(button, asked, new)
            return
        for button in step.buttons:
            new = {k: v for k, v in values.items() if k != key}
            if key == "attachments":
                if button.value is not None:
                    if button.value not in takes:
                        continue  # the engine hides it
                    new[key] = frozenset({button.value})
            elif button.value is not None:
                new[key] = button.value
            if key == "machine" and "attachments" in new:
                new["attachments"] &= offered(self.cat, new.get("machine"))
            follow(button, asked, new)

    def answer_to(self, step, asked, values):
        """Which of yes and no a condition can give here."""
        test = step.test
        if test is None or test.var not in ANSWERS:
            return ("yes", "no")
        if test.var not in asked:
            self.warn(
                "not_asked_yet",
                f"{_capital(_name(step))} looks at {ANSWERS[test.var]}, which some customers "
                "have not been asked yet.",
                step,
            )
        answer = values.get(test.var)
        if test.op == "is_set":
            met = test.var in values
        elif test.op == "includes":
            met = isinstance(answer, frozenset) and test.value in answer
        else:
            met = (answer == test.value) == (test.op == "is")
        return ("yes",) if met else ("no",)

    def early_alerts(self, step, values):
        """A message to the team that names the customer before they have said who they are."""
        if "name" in values and "phone" in values:
            return
        for button, actions in ((None, step.actions), *((b, b.actions) for b in step.buttons)):
            for action in actions:
                if action.type not in RUNS or (action.to or {}).get("kind") == "visitor":
                    continue
                text = f"{action.subject} {action.body}"
                built_in = action.type == "notify_team" and not action.body.strip()
                if not built_in and not any(part in text for part in _PERSONAL):
                    continue
                on = f"on the '{_short(button.label)}' button " if button else ""
                self.warn(
                    "alert_before_details",
                    f"The message {on}on {_name(step)} is sent before the customer has given "
                    "their name and phone number, so it cannot say who they are. To get those, "
                    "move it to a later step.",
                    step,
                    button,
                )

    def quote_end(self, step, values):
        name = _name(step)
        lacks = [ANSWERS[k] for k in ("name", "phone") if k not in values]
        if lacks:
            self.error(
                "no_phone_or_name",
                f"A customer can get to {name} without giving {_list(lacks)}. Ask for it on "
                "every way there, and do not make that question optional.",
                step,
            )
        lacks = [ANSWERS[k] for k in ("machine", "zip") if k not in values]
        if "start_at" not in values or "return_at" not in values:
            lacks.append("the rental dates")
        if lacks:
            self.warn(
                "missing_details",
                f"A customer can get to {name} without giving {_list(lacks)}, so the quote "
                "will be harder to work out.",
                step,
            )

    def traps(self, seen, links, exits, stuck, looping):
        """Rule 4: from every state a chat can be in, there is a way to finish."""
        back = {}
        for state, out in links.items():
            for new in out:
                back.setdefault(new, []).append(state)
        # A circle that asks nothing is reported by itself, not again as a dead end.
        fine = set(exits) | {state for state in seen if state[0] in looping}
        todo = list(fine)
        while todo:
            for before in back.get(todo.pop(), ()):
                if before not in fine:
                    fine.add(before)
                    todo.append(before)
        trapped = {state[0] for state in seen - fine}
        dead = {state[0] for state in stuck}
        lines = {
            sid: [b.target for b in self.graph.steps[sid].buttons if b.target in trapped]
            for sid in trapped
        }
        # Name the dead ends and the steps the customer goes round, not all that lead there.
        circling = {
            sid
            for sid in trapped
            if self.graph.steps[sid].kind not in QUIET and sid in _reach(lines, sid)
        }
        named = (trapped & dead) | circling
        for step in self.graph.steps.values():
            if step.id not in (named or trapped):
                continue
            if step.id in dead:
                message = (
                    f"{_capital(_name(step))} is a dead end: a customer who gets there cannot "
                    "carry on. Give it a button that leads to another step."
                )
            else:
                message = (
                    f"A customer who reaches {_name(step)} can never finish the chat: every way "
                    "on goes round in a circle. Connect one of its buttons towards an end."
                )
            self.error("dead_end", message, step)

    def attachment_menus(self, machines):
        """Rule 7, for the menus a chat can reach."""
        for sid, reached in machines.items():
            step = self.graph.steps[sid]
            name = _name(step)
            if None in reached:
                self.error(
                    "attachments_without_machine",
                    f"A customer can reach {name} without having chosen a machine. Ask which "
                    "machine first.",
                    step,
                )
            known = sorted(m for m in reached if m in self.cat.machines)
            if not known:
                continue
            for button in step.buttons:
                code = button.value
                if code is None or code not in self.cat.attachments:
                    continue
                hidden = [m for m in known if code not in self.cat.fits.get(m, ())]
                thing = self.cat.attachments[code]
                if len(hidden) == len(known):
                    self.error(
                        "attachment_fits_none",
                        f"'{thing}' on {name} fits no machine that gets there "
                        f"({_list([self.cat.machines[m] for m in known])}). Remove it.",
                        step,
                        button,
                    )
                elif hidden:
                    self.warn(
                        "attachment_hidden",
                        f"'{thing}' on {name} will be hidden for "
                        f"{_list([self.cat.machines[m] for m in hidden])}.",
                        step,
                        button,
                    )
