"""Which column is what, and which rows are rentals (backend.md section 6, steps 4 and 5).

No database here. Saved mappings go by heading name, so a reordered export reuses them.
"""

import itertools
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
HEADER_SEARCH = 20  # the rows of a sheet that may hold its headings
# A heading that names a phone or an email, whatever words stand around it.
_REACH = re.compile(r"phone|e-?mail|(?<![a-z])(mobile|cell|tel|ph)(?![a-z])", re.IGNORECASE)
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
    "renter": "full_name",
    "renter name": "full_name",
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
    "contact number": "phone",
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
# Words that finish a heading written over two lines, such as "Customer" over "Name".
_ENDINGS = {"name", "number", "no", "address", "phone", "email", "e", "mail", "type", "id"}
_BETWEEN_ADDRESSES = re.compile(r"[\s<>(),;:\"']+")


def _one_line(cell):
    """A heading wrapped inside its cell ("Social", new line, "Security") reads as one line."""
    return " ".join(cell.split())


def locked(heading):
    return bool(LOCKED.search(_one_line(heading)))


def _key(heading):
    return " ".join(re.sub(r"[^a-z]+", " ", heading.casefold()).split())


def _private_name(cell):
    return len(cell) <= _SHORT and bool(_LOCKED_WORD.search(_one_line(cell)))


def emails_in(text):
    # Only the pieces that could be an address. A pattern run over a whole long cell takes minutes.
    pieces = (p for p in _BETWEEN_ADDRESSES.split(text) if "@" in p and len(p) <= _LOOKED_AT)
    found = (normalize.email(piece) for piece in pieces)
    return list(dict.fromkeys(address for address in found if address))


def _has_address(row):
    """Is there a phone number or an email address: then it is a row of data, not of headings."""
    cells = (cell[:_LOOKED_AT] for cell in row if cell)
    return any(normalize.phones(cell) or emails_in(cell) for cell in cells)


def _usual(cell):
    """A heading of a column the portal may read: a name it knows, or one for a phone or an email.
    Nothing written over or under such a heading closes its column.
    """
    key = _key(cell)
    return len(cell) <= _SHORT and (key in _HEADINGS or key in _VAGUE or bool(_REACH.search(cell)))


def _heading_row(rows):
    """Of the first 20 rows, the one that looks most like column names, or None.

    It holds two column names or three cells of words, and no phone number or email address. Below
    a person's row it must be wider than that row: headings are not below the people. A person's
    row holds a phone or an email among three or more cells, under a row that names a column. With
    fewer cells, or over all the names, it is the office's address.

    Rows with two usual names come first, then rows with one. Among equals the widest wins, then
    the earlier: a row of data can hold such words too ("Company", "Email"). Private names count
    only in a row with no usual one ("Gift Card" is data).
    """
    ranked, people = [], 0  # the most cells filled by a person's row so far
    named = False  # has a row ranked so far named a column?
    for index, row in enumerate(rows[:HEADER_SEARCH]):
        filled = sum(map(bool, row))
        if filled <= people:
            continue  # data: not worth the time of looking for phone numbers in it
        if _has_address(row):
            if filled > 2 and named:
                people = filled
            continue
        names = sum(_usual(cell) or _private_name(cell) for cell in row)
        words = sum(any(c.isalpha() for c in cell) for cell in row)
        if names >= 2 or words >= 3:
            named = named or names > 0
            usual = sum(map(_usual, row))
            private = 0 if usual else sum(map(_private_name, row))
            ranked.append((min(usual, 2), private, filled, -index))
    return -max(ranked)[-1] if ranked else None


def guess_header(rows):
    """The index of the row taken for the headings until somebody chooses another."""
    return _heading_row(rows) or 0


def _second_line(under, headings):
    """Is the line under the headings more of them, and not the first row of data?

    It holds no digit or address, and either fills every column that is headed or writes nothing
    but the end of a heading (see _ENDINGS) in the usual ones. A person without a phone does
    neither.
    """
    if _has_address(under) or any(c.isdigit() for cell in under for c in cell):
        return False
    pairs = list(zip(under, headings, strict=True))
    return all(value for value, name in pairs if name) or all(
        set(_key(value).split()) <= _ENDINGS for value, name in pairs if _usual(name)
    )


def _beside(rows, header):
    """The lines that say, with rows[header], what its columns are: those over it up to an empty
    one, and the next filled one where that is a second line of headings.
    """
    over = itertools.takewhile(any, reversed(rows[:header]))
    lines = [row for row in over if any(row[1:]) and not _has_address(row)]  # [1:]: not a title
    under = next((row for row in rows[header + 1 :] if any(row)), None)
    if under and _second_line(under, rows[header]):
        lines.append(under)
    return lines


def locked_columns(rows, header):
    """For each column of a sheet whose headings are in rows[header]: is it never read?

    By its heading. By a private name in the row the portal itself takes for the headings. And,
    where its heading is not a usual one, by a private name beside the heading (see _beside):
    headings of two lines. What is closed under the portal's own row stays closed whichever row
    was chosen, also when the chosen cell is a usual one ("Phone:" of a letterhead).
    """
    chosen, found = rows[header], _heading_row(rows)
    guessed = header if found is None else found
    own, its_lines = rows[guessed], _beside(rows, guessed)
    beside = its_lines + _beside(rows, header)
    return [
        locked(cell)
        or _private_name(own[column])
        or (not _usual(own[column]) and any(_private_name(row[column]) for row in its_lines))
        or (not _usual(cell) and any(_private_name(row[column]) for row in beside))
        for column, cell in enumerate(chosen)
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
