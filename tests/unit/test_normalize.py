"""A2: the one phone and email normaliser."""

import subprocess
import sys

import pytest

from apps.core.normalize import Phone, email, phone, phones, textable

# 555-0100 to 555-0199 are reserved for fiction in every area code.
MAIN = "+19045550100"


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("9045550100", Phone(MAIN)),
        ("(904) 555-0100", Phone(MAIN)),
        ("1-904-555-0100", Phone(MAIN)),
        ("+1 904 555 0100", Phone(MAIN)),
        ("９０４５５５０１００", Phone(MAIN)),  # full-width digits
        (9045550112, Phone("+19045550112")),
        (9045550112.0, Phone("+19045550112")),  # a spreadsheet float
        ("9045550112.0", Phone("+19045550112")),  # the same, already made into text
        ("(904) 555-0100 ext. 7", Phone(MAIN, "7")),
        ("904-555-0100 x12", Phone(MAIN, "12")),
        ("555-0100", None),  # no area code
        ("904-555", None),
        ("call the office", None),
        ("", None),
        (None, None),
    ],
)
def test_one_phone(typed, expected):
    assert phone(typed) == expected


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("904-555-0100 / 904-555-0101", [Phone(MAIN), Phone("+19045550101")]),
        ("9045550100;9045550101", [Phone(MAIN), Phone("+19045550101")]),
        (
            "Bob 904.555.0100, cell (904) 555-0101 ext 3; office 5550102",
            [Phone(MAIN), Phone("+19045550101", "3")],
        ),
        ("904-555-0100 or (904) 555-0100", [Phone(MAIN)]),  # the same number once
        (9045550112.0, [Phone("+19045550112")]),
        ("DOB 01/02/1990, ref 123", []),
        (None, []),
    ],
)
def test_several_numbers_in_a_cell(cell, expected):
    assert phones(cell) == expected


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (MAIN, True),
        ("904-555-0199", True),
        ("800-555-0100", False),  # toll-free
        ("888-555-0100", False),  # toll-free
        ("900-555-0100", False),  # premium
        ("416-555-0100", False),  # Canada
        ("+44 20 7946 0958", False),  # not North America (a range reserved for drama)
        ("555-0100", False),  # not a whole number
        ("", False),
    ],
)
def test_textable(number, expected):
    assert textable(number) is expected


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("a@example.com", "a@example.com"),
        ("  John.Doe+Rent@Example.COM ", "john.doe+rent@example.com"),  # dots and +tags stay
        ("<a@example.com>", "a@example.com"),
        ("mailto:a@example.com", "a@example.com"),
        ("<mailto:A@example.com>;", "a@example.com"),
        ("a@example.com.", "a@example.com"),
        ("a@example.com, ", "a@example.com"),
        ("a@example", None),
        ("a@localhost.test", None),  # reserved names are rejected
        ("a example.com", None),
        ("", None),
        (None, None),
    ],
)
def test_email(typed, expected):
    assert email(typed) == expected


def test_it_does_not_load_django():
    code = "import sys, apps.core.normalize; print('django' in sys.modules)"
    run = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert run.stdout.strip() == "False"
