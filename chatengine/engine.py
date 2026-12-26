"""Walks a flow: one visitor event in, the next screen and the effects out (chat.md section 3).

Pure: no database, no clock (the caller passes `now`), and nothing a visitor sends makes it
raise. Input that is stale or does not belong on the screen changes nothing.
"""

import logging
import re
import unicodedata
from datetime import datetime, timedelta

import phonenumbers

from apps.core import normalize

from .types import (
    CLOSED,
    CONSENT,
    DONE,
    HANDED_OVER,
    PHONE,
    STATE_VERSION,
    SUMMARY,
    Agree,
    Answer,
    Back,
    Confirm,
    Control,
    Handover,
    Press,
    RecordConsent,
    Restart,
    Result,
    Run,
    SaveLead,
    Say,
    Skip,
    State,
    View,
)

log = logging.getLogger(__name__)

MAX_HOPS = 50  # steps walked without waiting before the chat goes to a person
MAX_TRAIL = 100
MAX_INPUT = 2000  # nothing longer is looked at
RUNS = ("send_email", "send_sms", "notify_team")

STATUS = {DONE: "confirmed", HANDED_OVER: "handed_over", CLOSED: "closed"}
INPUTS = {
    "zip": "zip",
    "start_at": "datetime",
    "return_at": "datetime",
    "phone": "tel",
    "email": "email",
    "note": "textarea",
}
# The order and names of the lines on the summary.
LINES = (
    ("machine", "Machine"),
    ("attachments", "Attachments"),
    ("operator", "Operator"),
    ("delivery", "Delivery or pickup"),
    ("zip", "Job site ZIP"),
    ("start_at", "Start"),
    ("return_at", "Return"),
    ("name", "Name"),
    ("phone", "Phone"),
    ("email", "Email"),
    ("note", "Notes"),
)
NOT_A_BOOKING = "This is a quote request, not a confirmed booking."


def offered(cat, machine):
    """The attachment codes a machine takes; with no machine, those every machine takes."""
    if machine:
        takes = cat.fits.get(machine, frozenset())
    else:
        takes = frozenset.intersection(*cat.fits.values()) if cat.fits else frozenset()
    return takes & cat.attachments.keys()


def _prune(answers, cat):
    if "attachments" in answers:
        takes = offered(cat, answers.get("machine"))
        answers["attachments"] = [code for code in answers["attachments"] if code in takes]


# Checking what was typed. Each gives (value, None) or (None, message).


def typed_text(text):
    """What a visitor typed, as it is checked: without unstorable characters or outer spaces."""
    return _clean(text).strip()


def _clean(text):
    """Typed text without characters that cannot be stored."""
    if not isinstance(text, str):
        return ""
    text = text[: MAX_INPUT + 1].replace("\r\n", "\n")
    return "".join(c for c in text if c == "\n" or unicodedata.category(c) not in ("Cc", "Cs"))


def _phone(text):
    found = normalize.phone(text) if len(text) <= 60 else None
    if not found or phonenumbers.region_code_for_number(phonenumbers.parse(found.e164)) != "US":
        return None, "Enter a US phone number with its area code."
    if found.extension:
        return None, "Enter a number that reaches you directly, without an extension."
    return found.e164, None


def _email(text):
    found = normalize.email(text) if len(text) <= 320 else None
    return (found, None) if found else (None, "Enter an email address like name@example.com.")


def _zip(text):
    match = re.fullmatch(r"([0-9]{5})(?:[- ]?[0-9]{4})?", text)
    return (match[1], None) if match else (None, "Enter a 5 digit ZIP code.")


def _in_hours(moment, cat):
    at, opens, closes = moment.time(), cat.business_open, cat.business_close
    if opens < closes:
        return opens <= at <= closes
    return at >= opens or at <= closes


def _clock(value):
    return f"{value.hour % 12 or 12}:{value:%M %p}"


def _when(text, cat):
    """A date and time typed on the business's clock."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:00)?", text):
        return None, "Choose a date and a time."
    try:
        moment = datetime.fromisoformat(text).replace(tzinfo=cat.tz)
    except ValueError:
        return None, "Choose a date and a time."
    if not _in_hours(moment, cat):
        hours = f"{_clock(cat.business_open)} and {_clock(cat.business_close)}"
        return None, f"Choose a time between {hours}."
    return moment, None


def _start_at(text, answers, cat, now):
    moment, error = _when(text, cat)
    if error:
        return None, error
    now = now.astimezone(cat.tz).replace(second=0, microsecond=0)
    if moment < now:
        return None, "That time has passed. Choose a later one."
    if moment > now + timedelta(days=365):
        return None, "Choose a date within the next year."
    return moment.isoformat(), None


def _return_at(text, answers, cat, now):
    moment, error = _when(text, cat)
    if error:
        return None, error
    if moment < now.astimezone(cat.tz):
        return None, "That time has passed. Choose a later one."
    if moment > now + timedelta(days=730):
        return None, "Choose an earlier date."
    if "start_at" in answers and not _a_day_apart(answers["start_at"], moment, cat):
        return None, "The shortest rental is one day. Choose a later return."
    return moment.isoformat(), None


def _a_day_apart(start_at, end, cat):
    # Compared on the wall clock, so the same time next day still counts when clocks change.
    start = datetime.fromisoformat(start_at).astimezone(cat.tz)
    return end >= start + timedelta(hours=24)


def _validate(save_as, raw, answers, cat, now):
    text = typed_text(raw)
    if not text:
        return None, "Please fill this in."
    if save_as in ("start_at", "return_at"):
        check = _start_at if save_as == "start_at" else _return_at
        return check(text, answers, cat, now)
    if save_as == "phone":
        return _phone(text)
    if save_as == "email":
        return _email(text)
    if save_as == "zip":
        return _zip(text)
    if save_as == "name":
        text = " ".join(text.split())
        return (text, None) if len(text) <= 80 else (None, "Use 80 characters or fewer.")
    return (text, None) if len(text) <= 1000 else (None, "Use 1000 characters or fewer.")


# Showing things.


def _national(number):
    try:
        parsed = phonenumbers.parse(number, "US")
    except phonenumbers.NumberParseException:
        return number
    if not phonenumbers.is_valid_number(parsed):
        return number
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.NATIONAL)


def _shown(key, value, cat):
    """An answer as the visitor reads it."""
    if key == "machine":
        return cat.machines.get(value, value)
    if key == "attachments":
        return ", ".join(cat.attachments.get(code, code) for code in value) or "None"
    if key == "operator":
        return {"yes": "Yes", "no": "No"}.get(value, value)
    if key == "delivery":
        return {"delivery": "Delivery", "pickup": "Pickup"}.get(value, value)
    if key in ("start_at", "return_at"):
        moment = datetime.fromisoformat(value).astimezone(cat.tz)
        return f"{moment:%a, %b} {moment.day} {moment.year}, {_clock(moment)}"
    if key == "phone":
        return _national(value)
    return value


def _offered_buttons(step, answers, cat):
    """The buttons of a menu that can be shown today: withdrawn equipment disappears."""
    if step.save_as == "attachments":
        takes = offered(cat, answers.get("machine"))
        return [b for b in step.buttons if b.value is None or b.value in takes]
    if step.save_as == "machine":
        return [b for b in step.buttons if b.value is None or b.value in cat.machines]
    return list(step.buttons)


def _consent_boxes(cat, answers):
    return [b for b in cat.consent.boxes if b.key != "email_marketing" or "email" in answers]


def view(graph, state, cat, errors=None, typed=""):
    """The current screen. Used for every answer and after a reload; no effects."""
    errors = errors or {}
    answers = state.answers
    can_back = state.status == "open" and bool(state.trail)
    office = _national(cat.office_phone) if cat.office_phone else ""
    call = (f"Or call us at {office}.",) if office else ()

    def screen(kind, text, controls=(), notes=()):
        return View(state.step, kind, text, tuple(controls), can_back, errors, tuple(notes))

    if state.step == PHONE:
        if "handover_pending" in state.flags:
            text = "Sure, our team can help. What is the best number to reach you?"
        else:
            text = (
                "What is the best phone number for you? We will call you about this quote request."
            )
        controls = (
            Control("input", "phone", input="tel", value=typed),
            Control("submit", label="Send"),
        )
        return screen("phone", text, controls, call)
    if state.step == CONSENT:
        controls = [Control("box", b.key, b.text) for b in _consent_boxes(cat, answers)]
        controls.append(Control("agree", label="Continue"))
        return screen("consent", "These boxes are optional.", controls)
    if state.step == SUMMARY:
        notes = [
            f"{label}: {_shown(key, answers[key], cat)}" for key, label in LINES if key in answers
        ]
        return screen(
            "summary",
            "Please check your quote request.",
            (Control("confirm", label="Confirm"),),
            (*notes, NOT_A_BOOKING),
        )
    if state.step == HANDED_OVER:
        text = "Thank you. Our team has your request and will contact you."
        return screen("handed_over", text, notes=call)
    if state.step == DONE:
        end = graph.steps[state.resume]
        return screen("done", end.done_text or "Thank you. We have your quote request.", notes=call)
    if state.step == CLOSED:
        step = graph.steps.get(state.resume)
        return screen("closed", step.text if step else "", notes=call)

    step = graph.steps[state.step]
    if step.kind == "question":
        value = typed
        if not errors and step.save_as in answers:
            value = str(answers[step.save_as])
            if step.save_as in ("start_at", "return_at"):
                value = value[:16]
        submit = step.buttons[0] if step.buttons else None
        controls = [
            Control(
                "input", step.save_as or "text", input=INPUTS.get(step.save_as, "text"), value=value
            ),
            Control("submit", submit.id if submit else "", submit.label if submit else "Next"),
        ]
        if step.optional:
            controls.append(Control("skip", label="Skip"))
        return screen("question", step.text, controls)
    controls = []
    for button in _offered_buttons(step, answers, cat):
        tick = step.select == "many" and button.value is not None
        controls.append(Control("check" if tick else "button", button.id, button.label))
    return screen("menu", step.text, controls)


class _Turn:
    """One event being applied: a changeable copy of the state and the effects so far."""

    def __init__(self, graph, cat, state):
        self.graph, self.cat = graph, cat
        self.step = state.step
        self.seq = state.seq
        self.answers = dict(state.answers)
        self.trail = list(state.trail)
        self.done = set(state.done)
        self.consent = state.consent
        self.flags = set(state.flags)
        self.resume = state.resume
        self.effects = []

    def state(self):
        self.flags.discard("zip_unknown")
        if self.cat.zips and "zip" in self.answers and self.answers["zip"] not in self.cat.zips:
            self.flags.add("zip_unknown")
        return State(
            step=self.step,
            seq=self.seq,
            answers=dict(self.answers),
            trail=tuple(self.trail[-MAX_TRAIL:]),
            done=frozenset(self.done),
            consent=self.consent,
            flags=frozenset(self.flags),
            resume=self.resume,
            status=STATUS.get(self.step, "open"),
        )

    def heard(self, text):
        self.effects.append(Say("visitor", self.step, text))

    def leave(self):
        """Remember this screen for Back."""
        self.trail.append((self.step, dict(self.answers)))

    def has_contact(self):
        return "phone" in self.answers or "email" in self.answers

    def save(self, trigger, complete=False):
        if self.has_contact():
            self.effects.append(SaveLead(trigger, dict(self.answers), complete))

    def act(self, actions):
        """Do a step's or a button's actions. True if the chat must go to a person."""
        person = False
        for action in actions:
            if action.type == "handover":
                person = True
            elif action.type == "create_lead":
                self.save("create_lead", complete=True)
            elif action.type in RUNS and action.id not in self.done:
                self.done.add(action.id)
                self.effects.append(Run(action))
        return person

    def show_consent(self):
        """The boxes, or straight to the summary while no wording is published."""
        if _consent_boxes(self.cat, self.answers):
            return self.show(CONSENT)
        self.consent = {"boxes": []}
        return self.show(SUMMARY)

    def shown_wording(self):
        """The boxes on the screen and their versions, as flags."""
        return {f"shown:{b.key}:{b.version}" for b in _consent_boxes(self.cat, self.answers)}

    def show(self, screen):
        """Arrive on a waiting or final screen and say what it asks."""
        self.step = screen
        if screen == CONSENT:
            # Kept so that a tick is only ever recorded against the words that were shown.
            self.flags = {f for f in self.flags if not f.startswith("shown:")}
            self.flags |= self.shown_wording()
        shown = view(self.graph, self.state(), self.cat)
        text = shown.text
        if screen in (SUMMARY, PHONE, HANDED_OVER, DONE, CLOSED):
            text = "\n".join([text, *shown.notes])
        self.effects.append(Say("bot", screen, text))

    def hand_over(self):
        # A person can only call back with a number, so ask for one first.
        if "phone" in self.answers:
            self.flags.discard("handover_pending")
            self.save("handover")
            self.show(HANDED_OVER)
            return
        # Back returns to the screen before; `resume` keeps naming the quote end, if any.
        self.flags.add("handover_pending")
        self.show(PHONE)

    def press(self, button):
        """Do a button's actions, then follow its line."""
        if self.act(button.actions):
            self.hand_over()
        else:
            self.go(button.target)

    def go(self, target):
        """Walk from a step until one waits for the visitor."""
        for _ in range(MAX_HOPS):
            step = self.graph.steps.get(target)
            if step is None:
                log.error("chat flow: a line goes nowhere (%s)", target)
                return self.hand_over()
            if step.kind == "end" and step.mode != "close":
                # The quote path. Its actions wait for Confirm.
                self.resume = step.id
                return self.show_consent() if "phone" in self.answers else self.show(PHONE)
            if step.kind == "message" and step.text:
                self.effects.append(Say("bot", step.id, step.text))
            person = self.act(step.actions)
            if step.kind == "end":
                self.resume = step.id
                return self.hand_over() if person else self.show(CLOSED)
            if person:
                return self.hand_over()
            if step.kind in ("menu", "question"):
                return self.show(step.id)
            button = self._way_on(step)
            if button is None:
                log.error("chat flow: %s has no way on", step.id)
                return self.hand_over()
            if self.act(button.actions):
                return self.hand_over()
            target = button.target
        log.error("chat flow: more than %s steps without a question", MAX_HOPS)
        return self.hand_over()

    def _way_on(self, step):
        """The button a message, action or condition step follows by itself."""
        if step.kind != "condition":
            return step.buttons[0] if step.buttons else None
        test = step.test
        if test is None:
            return None
        answer = self.answers.get(test.var)
        if test.op == "is_set":
            met = answer not in (None, "", [])
        elif test.op == "includes":
            met = isinstance(answer, list) and test.value in answer
        else:
            met = (answer == test.value) == (test.op == "is")
        wanted = "yes" if met else "no"
        return next((b for b in step.buttons if b.value == wanted), None)

    # One method per kind of event. Each returns None if the event does not belong here,
    # ({}, "") when it was applied, or (errors, typed) when a value was refused.

    def on_press(self, event, now):
        step = self.graph.steps.get(self.step)
        if step is None or step.kind != "menu":
            return None
        shown = {b.id: b for b in _offered_buttons(step, self.answers, self.cat)}
        button = shown.get(event.button) if isinstance(event.button, str) else None
        many = step.select == "many"
        if button is None or (many and button.value is not None):
            return None
        ticked = []
        if many:
            ids = event.chosen if isinstance(event.chosen, tuple | list) else (None,)
            if not all(isinstance(i, str) and i in shown and shown[i].value for i in ids):
                return None
            ticked = [b for b in shown.values() if b.id in ids]
        before = dict(self.answers)
        if many:
            if step.save_as:
                values = [b.value for b in ticked]
                self.answers[step.save_as] = (
                    values if step.save_as == "attachments" else ", ".join(values)
                )
        elif step.save_as:
            if button.value is None:
                self.answers.pop(step.save_as, None)
            elif step.save_as == "attachments":
                self.answers["attachments"] = [button.value]
            else:
                self.answers[step.save_as] = button.value
        if step.save_as == "machine":
            _prune(self.answers, self.cat)
        self.trail.append((self.step, before))
        self.heard(", ".join(b.label for b in ticked) or button.label)
        self.save("contact")
        self.press(button)
        return {}, ""

    def on_answer(self, event, now):
        if self.step == PHONE:
            value, error = _validate("phone", event.text, self.answers, self.cat, now)
            if error:
                return {"phone": error}, _clean(event.text)[:MAX_INPUT]
            self.leave()
            self.heard(_national(value))
            self.answers["phone"] = value
            if "handover_pending" in self.flags:
                self.hand_over()
            else:
                self.save("contact")
                self.go(self.resume)
            return {}, ""
        step = self.graph.steps.get(self.step)
        if step is None or step.kind != "question" or not step.buttons:
            return None
        key = step.save_as or "note"
        value, error = _validate(key, event.text, self.answers, self.cat, now)
        if error:
            return {key: error}, _clean(event.text)[:MAX_INPUT]
        self.leave()
        self.heard(_shown(key, value, self.cat))
        self.answers[key] = value
        if key == "start_at" and "return_at" in self.answers:
            end = datetime.fromisoformat(self.answers["return_at"]).astimezone(self.cat.tz)
            if not _a_day_apart(value, end, self.cat):
                del self.answers["return_at"]
        self.save("contact")
        self.press(step.buttons[0])
        return {}, ""

    def on_skip(self, event, now):
        step = self.graph.steps.get(self.step)
        if step is None or step.kind != "question" or not step.optional or not step.buttons:
            return None
        self.leave()
        self.heard("Skip")
        self.answers.pop(step.save_as or "note", None)
        self.save("contact")
        self.press(step.buttons[0])
        return {}, ""

    def on_agree(self, event, now):
        if self.step != CONSENT or not isinstance(event.ticked, tuple | list):
            return None
        boxes = _consent_boxes(self.cat, self.answers)
        keys = [b.key for b in boxes]
        if not all(isinstance(k, str) and k in keys for k in event.ticked):
            return None
        if {f for f in self.flags if f.startswith("shown:")} != self.shown_wording():
            # New wording was published while the old was on the screen: ask again.
            self.show(CONSENT)
            return {}, ""
        self.leave()
        self.heard("Continue")
        self.consent = {"boxes": [[b.key, b.version, b.key in event.ticked] for b in boxes]}
        self.show(SUMMARY)
        return {}, ""

    def on_confirm(self, event, now):
        if self.step != SUMMARY or self.consent is None or "phone" not in self.answers:
            return None
        end = self.graph.steps[self.resume]
        _prune(self.answers, self.cat)
        self.heard("Confirm")
        self.effects.append(RecordConsent(tuple(tuple(box) for box in self.consent["boxes"])))
        self.save("confirm", complete=True)
        # The lead is saved and complete already, so only the sends are left to do.
        self.act(a for a in end.actions if a.type in RUNS)
        self.show(DONE)
        return {}, ""

    def on_back(self, event, now):
        if STATUS.get(self.step) or not self.trail:
            return None
        self.heard("Back")
        screen, self.answers = self.trail.pop()
        self.answers = dict(self.answers)
        self.consent = None
        self.flags.discard("handover_pending")
        self.show(screen)
        return {}, ""

    def on_restart(self, event, now):
        # After a request is in, a new one is a new chat, so that it gets its own lead.
        if self.step in (DONE, HANDED_OVER):
            return None
        self.heard("Start over")
        self.answers, self.trail, self.consent, self.resume = {}, [], None, None
        self.flags.clear()
        self.step = self.graph.start
        self.go(self.graph.start)
        return {}, ""

    def on_handover(self, event, now):
        if self.step == HANDED_OVER or (self.step == PHONE and "handover_pending" in self.flags):
            return None
        if self.step != PHONE:
            self.leave()
        self.heard("Talk to a person")
        self.hand_over()
        return {}, ""


HANDLERS = {
    Press: _Turn.on_press,
    Answer: _Turn.on_answer,
    Skip: _Turn.on_skip,
    Agree: _Turn.on_agree,
    Confirm: _Turn.on_confirm,
    Back: _Turn.on_back,
    Restart: _Turn.on_restart,
    Handover: _Turn.on_handover,
}


def start(graph, cat, now):
    """A new chat: the first screen."""
    turn = _Turn(graph, cat, State(step=graph.start))
    turn.go(graph.start)
    state = turn.state()
    return Result(state, view(graph, state, cat), tuple(turn.effects))


def handle(graph, state, event, cat, now):
    """Apply one event. `now` must carry a time zone."""
    handler = HANDLERS.get(type(event))
    if handler is not None and type(event.seq) is int and event.seq == state.seq:
        turn = _Turn(graph, cat, state)
        outcome = handler(turn, event, now)
        if outcome is not None:
            errors, typed = outcome
            if errors:
                return Result(state, view(graph, state, cat, errors, typed), errors=errors)
            turn.seq += 1
            new = turn.state()
            return Result(new, view(graph, new, cat), tuple(turn.effects))
    return Result(state, view(graph, state, cat))


def dump_state(state):
    """The state as JSON data."""
    return {
        "v": state.v,
        "step": state.step,
        "seq": state.seq,
        "answers": dict(state.answers),
        "trail": [[screen, dict(answers)] for screen, answers in state.trail],
        "done": sorted(state.done),
        "consent": state.consent,
        "flags": sorted(state.flags),
        "resume": state.resume,
        "status": state.status,
    }


def load_state(data):
    if data["v"] != STATE_VERSION:
        raise ValueError(f"unknown chat state version {data['v']}")
    return State(
        step=data["step"],
        seq=data["seq"],
        answers=dict(data["answers"]),
        trail=tuple((screen, dict(answers)) for screen, answers in data["trail"]),
        done=frozenset(data["done"]),
        consent=data["consent"],
        flags=frozenset(data["flags"]),
        resume=data["resume"],
        status=data["status"],
    )
