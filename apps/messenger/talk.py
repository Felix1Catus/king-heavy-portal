"""Between the chat engine's screens and Messenger's messages. Pure: no database, no network.

`read` turns what a person sent into something to do on the screen they are on. `screen` draws a
screen as Messenger messages. Messenger has no tick boxes, date picker or long buttons, so:
boxes are tapped on and off one at a time, a date and a time are asked for with quick replies or
read from what is typed, and long choices are numbered.

The limits are Meta's: 13 quick replies, 20 characters on a quick reply, under 2,000 in a text.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from chatengine.types import Agree, Answer, Back, Confirm, Handover, Press, Restart, Skip

from . import when

MARK = "khe-portal"  # sent with every message, and returned on the Page's copy of it
MOST_REPLIES = 13
TITLE = 20
TEXT = 1900
# Payloads of the buttons that stay under the message box.
START, PERSON = "KHE_START", "KHE_PERSON"

WORDS = {
    "back": {"back", "go back"},
    "restart": {"start over", "restart", "start again"},
    "person": {
        "talk to a person",
        "person",
        "human",
        "agent",
        "representative",
        "talk to someone",
        "real person",
        "call me",
    },
    "start": {"start", "get a quote", "get started", "new quote", "new request", "quote", "menu"},
    "yes": {"yes", "y", "yeah", "yep", "sure", "ok", "okay", "agree", "i agree", "yes i agree"},
    "no": {"no", "n", "nope", "no thanks", "none", "nothing", "no thank you"},
    "done": {"continue", "done", "next", "no more", "thats all", "that is all"},
    "confirm": {"confirm", "yes", "correct", "looks good", "yes confirm", "ok"},
    "skip": {"skip"},
    "stop": {"stop", "stop all", "unsubscribe", "stop messaging me", "stop messages"},
}


@dataclass(frozen=True)
class Inbound:
    text: str = ""
    payload: str = ""  # of the quick reply or button tapped
    attachment: str = ""  # image, audio, file, sticker and so on


@dataclass(frozen=True)
class Do:
    """An event for the engine."""

    event: object


@dataclass(frozen=True)
class Stay:
    """Nothing for the engine yet: show the screen again with this kept."""

    pending: dict


@dataclass(frozen=True)
class Miss:
    """Not understood on this screen."""


@dataclass(frozen=True)
class Stale:
    """A button from an earlier screen."""


@dataclass(frozen=True)
class Here:
    """They would rather write than give a number: a person answers in Messenger."""


def plain(text):
    """Lower case without punctuation or extra spaces, as words are compared."""
    text = re.sub(r"[^\w\s+]", "", str(text or "").casefold())
    return " ".join(text.split())


def said(text, group):
    return plain(text) in WORDS[group]


def wants_person(inbound):
    """Tapped any "Talk to a person", even an old one, or typed it."""
    if not inbound.payload:
        return said(inbound.text, "person")
    parts = _parts(inbound.payload)
    return inbound.payload == PERSON or bool(parts and parts[1] == "person")


def payload(seq, verb, arg=""):
    return f"khe|{seq}|{verb}|{arg}"


def _parts(value):
    """(seq, verb, arg) of one of our payloads, or None."""
    pieces = str(value or "").split("|", 3)
    if len(pieces) != 4 or pieces[0] != "khe" or not pieces[1].isdigit():
        return None
    return int(pieces[1]), pieces[2], pieces[3]


def options(view):
    """The buttons and boxes of a menu, in order."""
    return [c for c in view.controls if c.type in ("button", "check")]


def _input(view):
    return next((c for c in view.controls if c.type == "input"), None)


def _values(view, graph_values):
    """label or value -> control id, for matching what was typed."""
    found = {}
    for number, control in enumerate(options(view), 1):
        keys = {plain(control.label)}
        if value := graph_values.get(control.id):
            keys.add(plain(value))
        keys.add(str(number))
        for key in keys:
            found.setdefault(key, control)
    return found


def read(inbound, view, pending, seq, *, today, graph_values=None, start_at=None, calling=False):
    """What to do about `inbound` on `view`.

    `graph_values` maps a button id to the value it stands for, `start_at` is the start already
    given (for a return), and `calling` is true while the number is asked so that we can call.
    """
    graph_values = graph_values or {}
    tapped = _parts(inbound.payload)
    if tapped:
        return _tapped(tapped, view, pending, seq)
    text = inbound.text.strip()
    if not text:
        return Miss()
    if said(text, "back"):
        return Do(Back(seq=seq)) if view.can_back else Miss()
    if said(text, "restart"):
        return Do(Restart(seq=seq))
    if said(text, "person"):
        return Do(Handover(seq=seq))
    match view.kind:
        case "menu":
            return _menu(text, view, pending, seq, graph_values)
        case "question":
            return _question(text, view, pending, seq, today, start_at)
        case "phone":
            if calling and len(re.sub(r"[^0-9]", "", text)) < 7:
                return Here()
            return Do(Answer(seq=seq, text=text))
        case "consent":
            if said(text, "yes"):
                return _box(view, pending, seq, ticked=True)
            if said(text, "no"):
                return _box(view, pending, seq, ticked=False)
            return Miss()
        case "summary":
            return Do(Confirm(seq=seq)) if said(text, "confirm") else Miss()
    return Miss()


def _tapped(tapped, view, pending, seq):
    at, verb, arg = tapped
    if at != seq:
        return Stale()
    match verb:
        case "press":
            return Do(Press(seq=seq, button=arg, chosen=tuple(pending.get("picked", []))))
        case "toggle":
            return _toggle(arg, pending)
        case "skip":
            return Do(Skip(seq=seq))
        case "confirm":
            return Do(Confirm(seq=seq))
        case "back":
            return Do(Back(seq=seq))
        case "restart":
            return Do(Restart(seq=seq))
        case "person":
            return Do(Handover(seq=seq))
        case "box":
            return _box(view, pending, seq, ticked=arg == "yes")
        case "day":
            return _moment(pending, seq, day=arg, at=pending.get("time"))
        case "time":
            return _moment(pending, seq, day=pending.get("day"), at=arg)
        case "until":
            return Do(Answer(seq=seq, text=arg))
    return Miss()


def _toggle(button, pending):
    picked = list(pending.get("picked", []))
    if button in picked:
        picked.remove(button)
    else:
        picked.append(button)
    return Stay(pending | {"picked": picked})


def _menu(text, view, pending, seq, graph_values):
    matches = _values(view, graph_values)
    control = matches.get(plain(text))
    many = any(c.type == "check" for c in view.controls)
    if many and control is None and (said(text, "done") or said(text, "no")):
        control = next((c for c in view.controls if c.type == "button"), None)
    if control is None:
        return Miss()
    if control.type == "check":
        return _toggle(control.id, pending)
    return Do(Press(seq=seq, button=control.id, chosen=tuple(pending.get("picked", []))))


COUNTS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4}


def _length(text):
    """A rental length typed as the buttons say it, such as "1 week" or "a day", or None."""
    # Not plain(): it drops "-" and ".", and "2-3 days" or "1.5 days" must not become 23 or 15.
    typed = " ".join(str(text).casefold().split()).rstrip(".!")
    match = re.fullmatch(r"(?:for )?(a|one|two|three|four|[0-9]{1,2}) ?(day|week)s?", typed)
    if not match:
        return None
    count = COUNTS.get(match[1]) or int(match[1])
    return timedelta(days=count * (7 if match[2] == "week" else 1))


def _after(start_at, length):
    """The same time of day, `length` after the start, as the engine reads it."""
    moment = datetime.combine(start_at.date() + length, start_at.time())
    return f"{moment:%Y-%m-%dT%H:%M}"


def _question(text, view, pending, seq, today, start_at):
    control = _input(view)
    optional = any(c.type == "skip" for c in view.controls)
    if optional and (said(text, "skip") or said(text, "no")):
        return Do(Skip(seq=seq))
    if control is None:
        return Miss()
    if control.input != "datetime":
        return Do(Answer(seq=seq, text=text))
    if control.id == "return_at" and start_at and (length := _length(text)):
        return Do(Answer(seq=seq, text=_after(start_at, length)))
    typed = when.parse(text, today)
    if typed is None:
        # The engine also takes 2026-12-28 09:00, and says what is wrong with anything else.
        return Do(Answer(seq=seq, text=text))
    if typed.unclear_time:
        kept = pending | ({"day": typed.day.isoformat()} if typed.day else {})
        return Stay(kept | {"unclear": True})
    day = typed.day.isoformat() if typed.day else pending.get("day")
    at = f"{typed.at:%H:%M}" if typed.at else pending.get("time")
    return _moment(pending, seq, day, at)


def _moment(pending, seq, day, at):
    """Both halves give an answer. One half is kept while the other is asked."""
    if day and at:
        return Do(Answer(seq=seq, text=f"{day}T{at}"))
    kept = {k: v for k, v in pending.items() if k not in ("day", "time", "unclear")}
    return Stay(kept | ({"day": day} if day else {}) | ({"time": at} if at else {}))


def _box(view, pending, seq, *, ticked):
    """Consent boxes are asked one at a time, each with its own yes or no."""
    boxes = [c for c in view.controls if c.type == "box"]
    answers = list(pending.get("boxes", []))[: len(boxes)]
    answers.append(ticked)
    if len(answers) < len(boxes):
        return Stay(pending | {"boxes": answers})
    keys = tuple(box.id for box, yes in zip(boxes, answers, strict=True) if yes)
    return Do(Agree(seq=seq, ticked=keys))


# Drawing.


def offer(text):
    """Words with the two ways on: a new quote, or a person."""
    return [text_message(text, [_reply("Get a quote", START), _reply("Talk to a person", PERSON)])]


def text_message(text, replies=()):
    message = {"text": text[:TEXT], "metadata": MARK}
    if replies:
        message["quick_replies"] = list(replies)[:MOST_REPLIES]
    return message


def texts(text):
    """A long text as several messages."""
    pieces = []
    while len(text) > TEXT:
        cut = text.rfind("\n", 0, TEXT)
        cut = cut if cut > 0 else TEXT
        pieces.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [text_message(piece) for piece in [*pieces, text] if piece]


def _reply(title, value):
    if len(title) > TITLE:
        title = title[: TITLE - 1] + "…"
    return {"content_type": "text", "title": title, "payload": value}


def _clock(moment):
    return f"{moment.hour % 12 or 12}:{moment:%M %p}"


def _dated(day):
    return f"{day:%a, %b} {day.day}"


def _days(seq, today):
    replies = [_reply("Today", payload(seq, "day", today.isoformat()))]
    replies.append(_reply("Tomorrow", payload(seq, "day", (today + timedelta(1)).isoformat())))
    for ahead in range(2, 7):
        day = today + timedelta(ahead)
        replies.append(_reply(_dated(day), payload(seq, "day", day.isoformat())))
    return replies


def _times(seq, opens, closes, day, now):
    """The open hours of a day, those gone today left out, as many as fit on the screen."""
    first = opens.hour + (1 if opens.minute else 0)
    last = closes.hour if closes > opens else 23
    hours = range(first, last + 1)
    if day == now.date().isoformat():
        hours = [hour for hour in hours if hour > now.hour]
    return [
        _reply(_clock(time(hour)), payload(seq, "time", f"{hour:02}:00"))
        for hour in hours[: MOST_REPLIES - 2]
    ]


def _returns(seq, start_at):
    """A rental length from the start already given, at the same time of day."""
    replies = []
    for title in ("1 day", "2 days", "3 days", "1 week", "2 weeks", "4 weeks"):
        replies.append(_reply(title, payload(seq, "until", _after(start_at, _length(title)))))
    return replies


def _footer(view, seq, *, person):
    replies = []
    if view.can_back:
        replies.append(_reply("Back", payload(seq, "back")))
    if person:
        replies.append(_reply("Talk to a person", payload(seq, "person")))
    return replies


@dataclass(frozen=True)
class Around:
    """What drawing needs besides the screen."""

    now: datetime  # on the business's clock
    opens: time
    closes: time
    start_at: datetime | None = None
    calling: bool = False  # the number is asked so that a person can call
    links: tuple[str, ...] = ()  # texting terms and privacy policy, under a consent box


def screen(view, pending, seq, around):
    """The screen as messages; the last one carries the quick replies."""
    text, replies = _body(view, pending, seq, around)
    footer = []
    if view.kind not in ("done", "handed_over", "closed"):
        footer = _footer(view, seq, person=not (view.kind == "phone" and around.calling))
    errors = "\n".join(view.errors.values())
    if errors:
        text = f"{errors}\n\n{text}"
    if len(replies) + len(footer) > MOST_REPLIES:
        # A choice matters more: asking for a person is also in the menu under the message box.
        footer = _footer(view, seq, person=False)
    replies = replies[: MOST_REPLIES - len(footer)] + footer
    *before, last = texts(text) or [text_message("…")]
    if replies:
        last["quick_replies"] = replies
    return [*before, last]


def _body(view, pending, seq, around):
    """(text, quick replies) of a screen, without Back and Talk to a person."""
    lines = [view.text, *view.notes]
    replies = []
    match view.kind:
        case "menu":
            return _menu_body(view, pending, seq)
        case "question":
            return _question_body(view, pending, seq, around)
        case "phone":
            if around.calling:
                lines.append("Or just type your question, and our team will answer you here.")
            replies.append({"content_type": "user_phone_number"})
        case "consent":
            boxes = [c for c in view.controls if c.type == "box"]
            box = boxes[min(len(pending.get("boxes", [])), len(boxes) - 1)]
            lines = ["This is optional. Do you agree?", box.label, *around.links]
            replies = [
                _reply("Yes, I agree", payload(seq, "box", "yes")),
                _reply("No thanks", payload(seq, "box", "no")),
            ]
        case "summary":
            replies = [
                _reply("Confirm", payload(seq, "confirm")),
                _reply("Start over", payload(seq, "restart")),
            ]
    return "\n".join(line for line in lines if line), replies


def _menu_body(view, pending, seq):
    choices = options(view)
    picked = pending.get("picked", [])
    many = any(c.type == "check" for c in choices)
    # Two places are kept for Back and Talk to a person.
    numbered = len(choices) > MOST_REPLIES - 2 or any(
        len(c.label) > (TITLE - 2 if c.type == "check" else TITLE) for c in choices
    )
    lines, replies = [view.text, *view.notes], []
    for number, control in enumerate(choices, 1):
        ticked = control.type == "check" and control.id in picked
        if numbered:
            lines.append(f"{number}. {control.label}{' ✓' if ticked else ''}")
        title = str(number) if numbered else control.label
        if ticked:
            title = f"✓ {title}"
        verb = "toggle" if control.type == "check" else "press"
        replies.append(_reply(title, payload(seq, verb, control.id)))
    if many:
        chosen = ", ".join(c.label for c in choices if c.id in picked)
        done = next((c.label for c in choices if c.type == "button"), "Continue")
        lines.append(f"Tap to add or remove, then {done}.")
        if chosen:
            lines.append(f"Chosen: {chosen}")
    return "\n".join(lines), replies


def _question_body(view, pending, seq, around):
    control = _input(view)
    optional = any(c.type == "skip" for c in view.controls)
    lines, replies = [view.text, *view.notes], []
    kind = control.input if control else "text"
    if kind == "datetime":
        day = pending.get("day")
        if day:
            chosen = date.fromisoformat(day)
            replies = _times(seq, around.opens, around.closes, day, around.now)
            how = "Tap one, or type" if replies else "Type"
            lines.append(f"What time on {_dated(chosen)}? {how} a time like 8:30 am.")
        else:
            if pending.get("time"):
                lines.append("Which day?")
            elif pending.get("unclear"):
                lines.append("Is that AM or PM? Type it like 8:00 am, after choosing a day.")
            else:
                lines.append("Tap a day, or type a date and time like 12/28 8am.")
            if control.id == "return_at" and around.start_at:
                replies = _returns(seq, around.start_at)
            else:
                replies = _days(seq, around.now.date())
        if day and pending.get("unclear"):
            lines.append("Please add AM or PM.")
    elif kind == "tel":
        replies = [{"content_type": "user_phone_number"}]
    elif kind == "email":
        replies = [{"content_type": "user_email"}]
    if optional:
        replies.append(_reply("Skip", payload(seq, "skip")))
    return "\n".join(line for line in lines if line), replies
