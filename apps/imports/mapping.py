"""Which column is what, and which rows are rentals (backend.md section 6, steps 4 and 5).

No database here. Saved mappings go by heading name, so a reordered export reuses them.
"""

import re
from collections import Counter

from apps.core import normalize

IGNORE = "ignore"
TARGETS = [
    (IGNORE, "Ignore"),
    ("first_name", "First name"),
    ("last_name", "Last name"),
    ("full_name", "Full name"),
    ("company", "Company"),
    ("phone", "Phone"),
    ("email", "Email"),
    ("contact_text", "Free text with a name, phone or email"),
    ("note", "Note"),
    ("tag", "Tag"),
]
# One of these must be mapped, or every row would be held.
REACHING = {"phone", "email", "contact_text"}
# Columns that are never read: licence, card, vehicle and birth date data.
LOCKED = re.compile(
    r"licen[sc]e|card|vin|plate|dob|ssn|birth|d\.o\.b|social.?sec|\blic\b|\bd/?l\b", re.IGNORECASE
)
# The same with card, VIN, plate, DOB and SSN as words of their own, for telling what a line of a
# sheet is: "Moving" and "Dobson" are no column names.
_LOCKED_WORD = re.compile(
    r"licen[sc]e|(?<![a-z])(card|vin|plate|dob|ssn)s?(?![a-z])|d\.o\.b|social.?sec|birth"
    r"|\blic\b|\bd/?l\b",
    re.IGNORECASE,
)
MAX_VALUES = 200  # a rule column with more different values than this is not a category
SAMPLES = 5
_SHORT = 40  # no column name is longer
_LOOKED_AT = 300  # characters of a cell that say what it holds

_HEADINGS = {
    "first name": "first_name",
    "firstname": "first_name",
    "last name": "last_name",
    "lastname": "last_name",
    "surname": "last_name",
    "name": "full_name",
    "full name": "full_name",
    "customer name": "full_name",
    "contact name": "full_name",
    "company": "company",
    "company name": "company",
    "business name": "company",
    "phone": "phone",
    "phone number": "phone",
    "mobile": "phone",
    "cell": "phone",
    "cell phone": "phone",
    "contact phone": "phone",
    "alternate phone": "phone",
    "alt phone": "phone",
    "work phone": "phone",
    "home phone": "phone",
    "email": "email",
    "e mail": "email",
    "email address": "email",
    "e mail address": "email",
    "note": "note",
    "notes": "note",
    "comments": "note",
    "tags": "tag",
}
# Headings that may hold a name or a number: what is in the column decides first.
_VAGUE = {"contact": "full_name", "customer": "full_name"}
_BETWEEN_ADDRESSES = re.compile(r"[\s<>(),;:\"']+")


def locked(heading):
    return bool(LOCKED.search(heading))


def _key(heading):
    return " ".join(re.sub(r"[^a-z]+", " ", heading.casefold()).split())


def _known_name(cell):
    return _key(cell) in _HEADINGS or _key(cell) in _VAGUE


def _private_name(cell):
    return len(cell) <= _SHORT and bool(_LOCKED_WORD.search(cell))


def emails_in(text):
    # Only the pieces that could be an address. A pattern run over a whole long cell takes minutes.
    pieces = (p for p in _BETWEEN_ADDRESSES.split(text) if "@" in p and len(p) <= _LOOKED_AT)
    found = (normalize.email(piece) for piece in pieces)
    return list(dict.fromkeys(address for address in found if address))


def _has_address(row):
    """Is there a phone number or an email address: then it is a row of data, not of headings."""
    cells = (cell[:_LOOKED_AT] for cell in row if cell)
    return any(normalize.phones(cell) or emails_in(cell) for cell in cells)


def names_in(row):
    """How many cells of a row are column names we know or never read. None in a row of data."""
    found = sum(len(cell) <= _SHORT and (_known_name(cell) or _private_name(cell)) for cell in row)
    return 0 if found and _has_address(row) else found


def locked_columns(rows, header):
    """For each column of a sheet whose headings are in rows[header]: is it never read?

    By its heading. Where that is not a name we know, also by a private column name written over it
    (headings of two lines, or a wrong row chosen) or in the line right under it.
    """
    chosen = rows[header]
    # Lines that may hold column names: not the single cell of a title, and no row of data.
    others = [row for row in rows[:header] if any(row[1:]) and not _has_address(row)]
    under = next((row for row in rows[header + 1 :] if any(row)), None)
    if under and not _has_address(under) and (any(map(_known_name, under)) or names_in(chosen) < 2):
        others.append(under)
    return [
        locked(cell)
        or (_key(cell) not in _HEADINGS and any(_private_name(row[index]) for row in others))
        for index, cell in enumerate(chosen)
    ]


def suggest(heading, values):
    """A target for a column, from its heading, else from what 60% of its cells are."""
    if locked(heading):
        return IGNORE
    key = _key(heading)
    if target := _HEADINGS.get(key):
        return target
    cells = [value[:_LOOKED_AT] for value in values if value]
    checks = (
        ("email", lambda cell: normalize.email(cell) is not None),
        ("phone", lambda cell: normalize.phone(cell) is not None),
        ("contact_text", lambda cell: bool(normalize.phones(cell) or emails_in(cell))),
    )
    for target, fits in checks:
        if cells and sum(map(fits, cells)) >= 0.6 * len(cells):
            return target
    return _VAGUE.get(key, IGNORE)


def initial_columns(names, never, suggested, saved):
    """The target offered for each column. `never` says which are never read, `suggested` what
    suggest() says of each, and `saved` holds earlier mappings' columns, best first.
    """
    chosen = []
    for name, private, suggestion in zip(names, never, suggested, strict=True):
        key = name.casefold()
        earlier = next((columns[key] for columns in saved if key in columns), None)
        chosen.append(IGNORE if private else earlier or suggestion)
    return chosen


def rule_key(value):
    """A rule value as compared: spacing and capitals do not matter."""
    return " ".join(value.split()).casefold()


def values_of(rows, column):
    """The different values of a column as (key, as written, rows), or None if too many."""
    counts, written = Counter(), {}
    for row in rows:
        key = rule_key(row[column])
        counts[key] += 1
        written.setdefault(key, " ".join(row[column].split()))
    if len(counts) > MAX_VALUES:
        return None
    return [(key, written[key], counts[key]) for key in sorted(counts)]


def is_rental(rules, cells):
    """`cells` is a row as {heading key: text}."""
    if rules.get("all"):
        return True
    return rule_key(cells.get(rules["column"], "")) in rules["values"]


def kept(names, row, columns):
    """The cells of the mapped columns, by heading. Nothing else of a row is stored."""
    return {
        name: cell
        for name, cell in zip(names, row, strict=True)
        if cell and not locked(name) and columns.get(name.casefold(), IGNORE) != IGNORE
    }
