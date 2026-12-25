"""A14: the merge renderer and the segment counter."""

import pytest

from apps.messaging.render import MergeError, check, render, render_subject
from apps.messaging.segments import encoding, segments


def test_fields_are_filled_and_empty_ones_take_their_fallback():
    text = "Hi {first_name|there}, your {machine} from {start|soon}."
    values = {"first_name": "Ann", "machine": "317G", "start": ""}
    assert render(text, values) == "Hi Ann, your 317G from soon."
    assert render("Hi {first_name|there}{zip}.", {"first_name": None}) == "Hi there."


def test_what_a_visitor_typed_is_not_read_again():
    typed = "{phone} {{ settings.SECRET_KEY }} {name.__class__}"
    assert render("From {name}.", {"name": typed, "phone": "secret"}) == f"From {typed}."


@pytest.mark.parametrize(
    "text",
    [
        "{nickname}",
        "{First_name}",
        "{first name}",
        "{first_name.__class__}",
        "{first_name!r}",
        "{0}",
        "{}",
        "{{first_name}}",
        "{first_name",
        "first_name}",
        "{first_name|a|b}",
        "{% load x %}",
    ],
)
def test_an_unknown_field_or_stray_bracket_is_rejected(text):
    with pytest.raises(MergeError):
        check(text)
    with pytest.raises(MergeError):
        render(text, {})


def test_a_subject_stays_on_one_line():
    assert render_subject("Lead: {name}", {"name": "Ann\r\nBcc: x@example.com"}) == (
        "Lead: Ann Bcc: x@example.com"
    )


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("", 0),
        ("a" * 160, 1),
        ("a" * 161, 2),
        ("a" * 306, 2),
        ("a" * 307, 3),
        ("€" * 80, 1),  # an extension character counts twice
        ("€" * 80 + "a", 2),
        ("a" * 152 + "€" + "a" * 8, 2),  # and is not split between two segments
        ("a" * 152 + "€" + "a" * 151, 2),
        ("a" * 152 + "€" + "a" * 152, 3),
        ("é" * 160, 1),
    ],
)
def test_gsm7_segments(text, count):
    assert encoding(text) == "GSM-7"
    assert segments(text) == count


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("ç" * 70, 1),  # not in GSM-7, though Ç is
        ("ç" * 71, 2),
        ("ç" * 134, 2),
        ("ç" * 135, 3),
        ("😀" * 35, 1),  # two units each
        ("😀" * 36, 2),
        ("a" * 66 + "😀" + "a" * 66, 3),  # it moves whole to the next segment
    ],
)
def test_ucs2_segments(text, count):
    assert encoding(text) == "UCS-2"
    assert segments(text) == count
