"""Messenger's messages and what people type: no database, no network. Made-up words only."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from apps.messenger import talk, when
from chatengine.types import Answer, Back, Control, Handover, Press, Skip, View

SATURDAY = date(2026, 12, 26)
JACKSONVILLE = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    ("text", "day", "at"),
    [
        ("today", "2026-12-26", None),
        ("tomorrow 8am", "2026-12-27", "08:00"),
        ("12/28", "2026-12-28", None),
        ("Dec 28", "2026-12-28", None),
        ("28 December at 5:30 pm", "2026-12-28", "17:30"),
        ("monday", "2026-12-28", None),
        ("friday, jan 1", "2027-01-01", None),
        ("1/5", "2027-01-05", None),
        ("08:00", None, "08:00"),
        ("noon", None, "12:00"),
    ],
)
def test_dates_and_times_as_people_type_them(text, day, at):
    typed = when.parse(text, SATURDAY)
    assert (typed.day.isoformat() if typed.day else None) == day
    assert (f"{typed.at:%H:%M}" if typed.at else None) == at


# A wrong date is worse than asking again: none of these is guessed.
@pytest.mark.parametrize(
    "text",
    ["saturday", "8", "2/29", "13/1", "monday jan 1", "tomorrow at 8", "soon", "x" * 61, ""],
)
def test_what_is_unclear_is_not_guessed(text):
    assert when.parse(text, SATURDAY) is None


def test_a_time_without_am_or_pm_is_asked_again():
    typed = when.parse("tomorrow 8:00", SATURDAY)
    assert typed.unclear_time
    assert typed.at is None
    assert typed.day == date(2026, 12, 27)


def menu(*labels, check=()):
    controls = [Control("check", f"c{n}", label) for n, label in enumerate(check, 1)]
    controls += [Control("button", f"b{n}", label) for n, label in enumerate(labels, 1)]
    return View("s1", "menu", "Which one?", tuple(controls), can_back=True)


def around(**fields):
    now = datetime(2026, 12, 26, 10, tzinfo=JACKSONVILLE)
    fields = {"now": now, "opens": time(7), "closes": time(2), **fields}
    return talk.Around(**fields)


def titles(message):
    return [reply.get("title") for reply in message.get("quick_replies", [])]


def read(view, *, pending=None, seq=3, **inbound):
    return talk.read(talk.Inbound(**inbound), view, pending or {}, seq, today=SATURDAY)


def test_a_tap_and_the_same_words_typed_do_the_same():
    view = menu("317G", "325G")
    tapped = read(view, payload=talk.payload(3, "press", "b2"))
    assert tapped == talk.Do(Press(seq=3, button="b2"))
    assert read(view, text="325g!") == tapped
    assert read(view, text="2") == tapped
    assert read(view, text="a bulldozer") == talk.Miss()


def test_a_button_from_an_earlier_screen_changes_nothing():
    assert read(menu("317G"), payload=talk.payload(2, "press", "b1")) == talk.Stale()


def test_back_and_a_person_can_always_be_typed():
    view = menu("317G")
    assert read(view, text="Back") == talk.Do(Back(seq=3))
    assert read(view, text="talk to a person") == talk.Do(Handover(seq=3))


def test_attachments_are_picked_one_tap_at_a_time():
    view = menu("Continue", check=("Hydraulic hammer", "Rock grapple"))
    first = read(view, payload=talk.payload(3, "toggle", "c1"))
    assert first == talk.Stay({"picked": ["c1"]})
    both = read(view, payload=talk.payload(3, "toggle", "c2"), pending=first.pending)
    assert both == talk.Stay({"picked": ["c1", "c2"]})
    off = read(view, payload=talk.payload(3, "toggle", "c1"), pending=both.pending)
    assert off == talk.Stay({"picked": ["c2"]})
    done = read(view, text="continue", pending=off.pending)
    assert done == talk.Do(Press(seq=3, button="b1", chosen=("c2",)))
    assert read(view, text="none") == talk.Do(Press(seq=3, button="b1", chosen=()))


def test_long_choices_are_numbered_so_nothing_is_cut():
    view = menu("Grading or land clearing", "Digging")
    message = talk.screen(view, {}, 3, around())[-1]
    assert "1. Grading or land clearing" in message["text"]
    assert titles(message) == ["1", "2", "Back", "Talk to a person"]
    assert message["metadata"] == talk.MARK


def test_no_screen_breaks_messengers_limits():
    view = menu(*[f"Choice number {n}" for n in range(1, 20)])
    message = talk.screen(view, {}, 3, around())[-1]
    assert len(message["quick_replies"]) <= talk.MOST_REPLIES
    assert all(len(title) <= talk.TITLE for title in titles(message))
    assert titles(message)[-1] == "Back"  # a choice matters more than the second button
    long = talk.texts("word " * 1000)
    assert len(long) > 1
    assert all(len(part["text"]) <= talk.TEXT for part in long)


def question(control, *, optional=False):
    controls = [control]
    if optional:
        controls.append(Control("skip", label="Skip"))
    return View("s2", "question", "When?", tuple(controls))


def test_a_day_is_kept_while_the_time_is_asked():
    view = question(Control("input", "start_at", input="datetime"))
    day = read(view, text="tomorrow")
    assert day == talk.Stay({"day": "2026-12-27"})
    message = talk.screen(view, day.pending, 3, around())[-1]
    assert titles(message)[0] == "7:00 AM"
    done = read(view, pending=day.pending, payload=talk.payload(3, "time", "09:00"))
    assert done == talk.Do(Answer(seq=3, text="2026-12-27T09:00"))


def test_hours_already_gone_today_are_not_offered():
    view = question(Control("input", "start_at", input="datetime"))
    message = talk.screen(view, {"day": "2026-12-26"}, 3, around())[-1]
    assert titles(message)[0] == "11:00 AM"


def test_a_return_is_offered_as_a_length_of_rental():
    view = question(Control("input", "return_at", input="datetime"))
    start = datetime(2026, 12, 28, 9, tzinfo=JACKSONVILLE)
    message = talk.screen(view, {}, 3, around(start_at=start))[-1]
    week = next(r for r in message["quick_replies"] if r["title"] == "1 week")
    assert week["payload"] == talk.payload(3, "until", "2027-01-04T09:00")


@pytest.mark.parametrize(
    ("typed", "back"),
    [("1 week", "2027-01-04"), ("3 days", "2026-12-31"), ("a day", "2026-12-29")],
)
def test_a_rental_length_typed_as_the_buttons_say_it(typed, back):
    view = question(Control("input", "return_at", input="datetime"))
    start = datetime(2026, 12, 28, 9, tzinfo=JACKSONVILLE)
    action = talk.read(talk.Inbound(text=typed), view, {}, 3, today=SATURDAY, start_at=start)
    assert action == talk.Do(Answer(seq=3, text=f"{back}T09:00"))


@pytest.mark.parametrize("typed", ["2-3 days", "1.5 days", "1/2 day", "1-2 weeks", "3 or 4 days"])
def test_a_range_or_a_fraction_is_not_turned_into_a_longer_rental(typed):
    view = question(Control("input", "return_at", input="datetime"))
    start = datetime(2026, 12, 28, 9, tzinfo=JACKSONVILLE)
    action = talk.read(talk.Inbound(text=typed), view, {}, 3, today=SATURDAY, start_at=start)
    assert action == talk.Do(Answer(seq=3, text=typed))  # the engine asks again


def test_an_evening_today_still_has_hours_to_tap():
    view = question(Control("input", "start_at", input="datetime"))
    evening = around(now=datetime(2026, 12, 26, 18, tzinfo=JACKSONVILLE))
    message = talk.screen(view, {"day": "2026-12-26"}, 3, evening)[-1]
    assert titles(message)[:2] == ["7:00 PM", "8:00 PM"]
    late = around(now=datetime(2026, 12, 26, 23, 30, tzinfo=JACKSONVILLE))
    message = talk.screen(view, {"day": "2026-12-26"}, 3, late)[-1]
    assert "Type a time" in message["text"]
    assert titles(message) == ["Talk to a person"]


def test_twelve_choices_all_stay_tappable():
    view = menu("Continue", check=[f"Attachment {n}" for n in range(1, 12)])
    message = talk.screen(view, {}, 3, around())[-1]
    assert titles(message) == [*[str(n) for n in range(1, 13)], "Back"]


def test_any_talk_to_a_person_button_counts_however_old():
    assert talk.wants_person(talk.Inbound(payload=talk.PERSON))
    assert talk.wants_person(talk.Inbound(payload=talk.payload(2, "person")))
    assert talk.wants_person(talk.Inbound(text="Call me!"))
    assert not talk.wants_person(talk.Inbound(payload=talk.payload(2, "back")))


def test_an_optional_question_can_be_skipped():
    view = question(Control("input", "email", input="email"), optional=True)
    assert read(view, text="no thanks") == talk.Do(Skip(seq=3))
    message = talk.screen(view, {}, 3, around())[-1]
    assert message["quick_replies"][0] == {"content_type": "user_email"}


def test_somebody_who_wants_a_person_need_not_give_a_number():
    view = View("phone", "phone", "Your number?", (Control("input", "phone", input="tel"),))
    asked = talk.read(
        talk.Inbound(text="do you deliver to Tampa?"), view, {}, 3, today=SATURDAY, calling=True
    )
    assert asked == talk.Here()
    number = talk.read(talk.Inbound(text="904 555 0142"), view, {}, 3, today=SATURDAY, calling=True)
    assert number == talk.Do(Answer(seq=3, text="904 555 0142"))


def test_each_consent_box_gets_its_own_yes_or_no():
    view = View(
        "consent",
        "consent",
        "",
        (Control("box", "sms_quote", "Text me about this request."), Control("agree")),
    )
    message = talk.screen(view, {}, 3, around(links=("Privacy policy: https://example.com/p",)))
    assert "Text me about this request." in message[-1]["text"]
    assert "https://example.com/p" in message[-1]["text"]
    assert titles(message[-1])[:2] == ["Yes, I agree", "No thanks"]
    assert read(view, text="no").event.ticked == ()
    assert read(view, text="yes").event.ticked == ("sms_quote",)
    assert read(view, text="maybe") == talk.Miss()
