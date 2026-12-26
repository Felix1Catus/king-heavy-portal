"""The data the chat engine takes and gives back (chat.md section 3).

Everything is frozen. No Django: the service layer builds a Catalog from the database and
applies the effects.
"""

from dataclasses import dataclass, field
from datetime import time
from zoneinfo import ZoneInfo

STATE_VERSION = 1

# Screens that are built into the engine, not drawn in the flow.
PHONE = "@phone"
CONSENT = "@consent"
SUMMARY = "@summary"
DONE = "@done"
HANDED_OVER = "@handed_over"
CLOSED = "@closed"


@dataclass(frozen=True)
class Box:
    key: str  # sms_quote, sms_marketing or email_marketing
    version: int
    text: str


@dataclass(frozen=True)
class Consent:
    boxes: tuple[Box, ...] = ()


@dataclass(frozen=True)
class Catalog:
    machines: dict[str, str]  # code to name, active ones only
    attachments: dict[str, str]
    fits: dict[str, frozenset[str]]  # machine code to the attachment codes it takes
    zips: frozenset[str]
    consent: Consent
    office_phone: str
    tz: ZoneInfo
    # Start and return times must fall inside these hours; close may be past midnight.
    business_open: time = time(7)
    business_close: time = time(2)


# The flow.


@dataclass(frozen=True)
class Action:
    id: str
    type: str  # create_lead, send_email, send_sms, notify_team or handover
    to: dict | None = None
    subject: str = ""
    body: str = ""
    template: str = ""


@dataclass(frozen=True)
class Button:
    id: str
    label: str
    target: str | None
    value: str | None = None
    actions: tuple[Action, ...] = ()


@dataclass(frozen=True)
class Test:
    var: str
    op: str  # is, is_not, includes or is_set
    value: str = ""


@dataclass(frozen=True)
class Step:
    id: str
    kind: str  # message, menu, question, condition, action or end
    x: int
    y: int
    text: str
    buttons: tuple[Button, ...]
    save_as: str | None = None
    select: str = "one"
    optional: bool = False
    test: Test | None = None
    mode: str | None = None  # an end step: quote or close
    done_text: str = ""
    actions: tuple[Action, ...] = ()


@dataclass(frozen=True)
class Graph:
    start: str
    next: int
    steps: dict[str, Step]


# The state of one chat.


@dataclass(frozen=True)
class State:
    step: str
    seq: int = 0
    answers: dict = field(default_factory=dict)
    trail: tuple[tuple[str, dict], ...] = ()  # (screen, answers as they were on it)
    done: frozenset[str] = frozenset()  # ids of actions that have run
    consent: dict | None = None  # {"boxes": [[key, version, ticked], ...]}
    flags: frozenset[str] = frozenset()  # zip_unknown, handover_pending
    resume: str | None = None  # the flow step behind the built-in screen on show
    status: str = "open"  # open, confirmed, handed_over or closed
    v: int = STATE_VERSION


# What the visitor did. Each carries the seq of the screen it was done on.


@dataclass(frozen=True, kw_only=True)
class Event:
    seq: int


@dataclass(frozen=True)
class Press(Event):
    button: str
    chosen: tuple[str, ...] = ()  # ids of the ticked boxes on a many-choice menu


@dataclass(frozen=True)
class Answer(Event):
    text: str


@dataclass(frozen=True)
class Skip(Event):
    pass


@dataclass(frozen=True)
class Agree(Event):
    ticked: tuple[str, ...] = ()  # consent box keys


@dataclass(frozen=True)
class Confirm(Event):
    pass


@dataclass(frozen=True)
class Back(Event):
    pass


@dataclass(frozen=True)
class Restart(Event):
    pass


@dataclass(frozen=True)
class Handover(Event):
    """Talk to a person."""


# What the service must do.


@dataclass(frozen=True)
class Say:
    role: str  # bot or visitor
    step: str
    text: str


@dataclass(frozen=True)
class SaveLead:
    trigger: str  # contact, confirm, handover or create_lead
    answers: dict
    complete: bool


@dataclass(frozen=True)
class Run:
    action: Action


@dataclass(frozen=True)
class RecordConsent:
    boxes: tuple[tuple[str, int, bool], ...]  # (key, version, ticked) for every box shown


Effect = Say | SaveLead | Run | RecordConsent


# What the visitor sees.


@dataclass(frozen=True)
class Control:
    """One thing on the screen.

    type is button (Press), check (a tick box sent in Press.chosen), input, submit, skip,
    box (a consent box, sent in Agree.ticked; it has no checked or required setting on
    purpose), agree or confirm.
    """

    type: str
    id: str = ""
    label: str = ""
    input: str = ""  # text, tel, email, zip, datetime or textarea
    value: str = ""


@dataclass(frozen=True)
class View:
    step: str
    kind: str  # the step's kind, or phone, consent, summary, done, handed_over, closed
    text: str
    controls: tuple[Control, ...] = ()
    can_back: bool = False
    errors: dict = field(default_factory=dict)
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Result:
    state: State
    view: View
    effects: tuple[Effect, ...] = ()
    errors: dict = field(default_factory=dict)
