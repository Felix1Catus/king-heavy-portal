"""The customer lines of Towbook calls, as a spreadsheet for the import screens. No database here.

Taken from a call: each contact's name, phone, email, address and problem-customer mark, and for
the person importing, the billing account, reason, machine and date. A contact has no address field
in the portal, so an address goes into the Note column. Nothing else is read into the
result: not the driver's licence a contact may carry, not the call's notes, attributes or
payments, which can hold card numbers.

Which calls are motor-club calls and which are heavy-equipment rentals is decided as the team's
"Towbook Reports" extension decides it (js/core.js).
"""

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from .client import day_of

COLUMNS = (
    "Name",
    "Phone",
    "Email",
    "Note",  # "Address: ..." when the call's contact has one; kept in the contact's notes
    "Rental",  # Yes for a heavy-equipment call: the column the rentals rule can use
    "Account",
    "Reason",
    "Equipment",
    "Last job",
    "Jobs",
    "Tags",
)
PROBLEM_TAG = "Towbook problem customer"
CANCELLED = 255
# What a call is, most telling first. A customer is tagged with the best of their calls, so that
# those who rent can be told from everyone else when the rentals tick is off.
RENTAL, OTHER_JOB, CLUB_JOB, CALLED_OFF = range(4)
KIND_TAGS = (
    "Towbook rental",
    "Towbook tow customer",
    "Towbook motor club",
    "Towbook cancelled only",
)
LEFT_OUT = {OTHER_JOB: "not_rental", CLUB_JOB: "motor_club", CALLED_OFF: "cancelled"}
CELL = 200  # the longest text taken from one field

MOTOR_CLUB_NAMES = (
    "allstate",
    "allied dispatch",
    "honk",
    "agero",
    "swoop",
    "trxnow",
    "out of network",
)
HEAVY_VEHICLE_WORDS = ("john deer", "skid steer", "mini excavator")

_MACHINE_PO = re.compile(r"\d{5,}|[A-Za-z]{1,4}\d{6,}")
_HEAVY_PO = re.compile(r"#\s*\d{3}(?!\d)")
_HEAVY_ACCOUNT = re.compile(r"heavy\s*-?\s*equip", re.IGNORECASE)
_CASH_WORD = re.compile(r"\bcash\b(?![\s-]*app)", re.IGNORECASE)
_NONCASH_PO = re.compile(r"\b(cc|credit|card|zelle|cashapp|cash\s*app|check)\b", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
# Card numbers as they are typed: unbroken, in fours (16 or 19 digits), or 4-6-5 (and 4-6-4). The
# look-ahead tries every group as the start, so that other digits in front do not hide one.
_GAP = r"[ ./_,:|*-]{1,3}"
_CARD = re.compile(
    rf"(?<!\d)(?=(\d{{13,19}}|\d{{4}}{_GAP}\d{{4}}{_GAP}\d{{4}}{_GAP}\d{{1,7}}"
    rf"|\d{{4}}{_GAP}\d{{6}}{_GAP}\d{{4,5}})(?!\d))"
)
_CARD_19 = re.compile(
    rf"(?<!\d)(?=(\d{{4}}{_GAP}\d{{4}}{_GAP}\d{{4}}{_GAP}\d{{4}}{_GAP}\d{{1,3}})(?!\d))"
)
# Sixteen digits broken only between fours (4-4-8, 8-8), or with more digits stuck to the end.
_CARD_FOURS = re.compile(rf"(?<!\d)(?=([2-6]\d{{3}}(?:(?:{_GAP})?\d{{4}}){{3}}))")
_LONG_RUN = re.compile(r"\d{17,}")  # a card with its expiry or code stuck to it
# A US number; the run of digits any other number is typed as; and an extension after either.
_US_NUMBER = re.compile(r"(?<!\d)(?:\+?1[ .-]*)?\(?\d{3}\)?[ ./-]*\d{3}[ ./-]*\d{4}(?!\d)")
_RUN = re.compile(r"[+(]?\d[\d ().-]*")
_EXTENSION = re.compile(r"\s*[,;]?\s*(?:ext\.?|extension|x|#)\s*(\d{1,6})", re.IGNORECASE)


_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "0123456789" * 2)


def _plain(text):
    """The text as the card and phone checks read it: full-width and Arabic digits and odd dashes
    made ordinary, and invisible marks removed."""
    return "".join(
        "-" if unicodedata.category(char) == "Pd" or char == "\u2212" else char
        for char in unicodedata.normalize("NFKC", text).translate(_ARABIC_DIGITS)
        if unicodedata.category(char) != "Cf"
    )


def _digits(text):
    return re.sub(r"\D", "", text)


def _luhn(digits):
    total = 0
    for index, digit in enumerate(reversed(digits)):
        value = int(digit) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def has_card_number(text):
    plain = _plain(text)
    if any(
        _luhn(_digits(match.group(1)))
        for pattern in (_CARD, _CARD_19, _CARD_FOURS)
        for match in pattern.finditer(plain)
    ):
        return True
    return any(
        run[0] in "23456" and (_luhn(run[:16]) or (run[:2] in ("34", "37") and _luhn(run[:15])))
        for run in _LONG_RUN.findall(plain)
    )


def _text(value):
    """One line of plain text, or "" for what is not text or holds a card number."""
    if not isinstance(value, str):
        return ""
    line = " ".join(_CONTROL.sub(" ", value).split())
    line = line.encode("utf-8", "ignore").decode()  # half an emoji cannot be written to a file
    # Looked at whole, then cut: a cut card number no longer passes the check.
    return "" if has_card_number(line) else line[:CELL]


def _safe(value):
    """Text that a spreadsheet will not take for a formula."""
    return _text(value).lstrip("=+-@ ")


def _number(value):
    """The first phone number typed in a field, with its extension, or "" if it holds none.

    Only the first goes into the file: the portal takes every number in a cell as that person's.
    A whole US number is looked for first, wherever it stands: a date, a gate code or a job number
    may come before it.
    """
    line = _plain(_text(value)).lstrip("=@ ")
    abroad = line.startswith("+") and not line.startswith("+1")
    for pattern in (_RUN,) if abroad else (_US_NUMBER, _RUN):
        for found in pattern.finditer(line):
            number = found.group().replace("/", "-").strip(" .-").rstrip("(").rstrip()
            if len(_digits(number)) >= 7 and not _made_up(number):
                extension = _EXTENSION.match(line, found.end())
                return f"{number} ext {extension[1]}" if extension else number
    return ""


def _made_up(number):
    """A placeholder such as 000-000-0000, or digits no phone has: nothing to know a person by."""
    digits = _digits(number)
    if len(set(digits)) == 1 or len(digits) > 15:
        return True
    if digits.endswith("1234567890") or digits == "1234567":
        return True
    if number.startswith("+") and not number.startswith("+1"):
        return False
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    if len(digits) == 10:  # a US area code and exchange never start with 0 or 1
        return digits[0] in "01" or digits[3] in "01"
    return len(digits) == 7 and digits[0] in "01"


def _dict(value):
    return value if isinstance(value, dict) else {}


def _dicts(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _po(call):
    po = call.get("purchaseOrderNumber")
    if not po:
        po = next(
            (a.get("value") for a in _dicts(call.get("attributes")) if a.get("attributeId") == 4),
            "",
        )
    return str(po or "").strip()


def _account(call):
    return " ".join(str(_dict(call.get("account")).get("company") or "").split())


def _squash(text):
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def is_motor_club(call):
    company = _squash(_account(call))
    if any(_squash(name) in company for name in MOTOR_CLUB_NAMES):
        return True
    po = _po(call)
    return bool(po) and not po.startswith("#") and _MACHINE_PO.fullmatch(po) is not None


def is_heavy_equipment(call):
    """By PO, then account or reason, then the machine, unless the call reads as a normal one."""
    po = _po(call)
    reason = str(_dict(call.get("reason")).get("name") or "")
    if _HEAVY_PO.match(po):
        return True
    if _HEAVY_ACCOUNT.search(_account(call)) or _HEAVY_ACCOUNT.search(reason):
        return True
    vehicles = _squash(
        " | ".join(
            " ".join(
                str(part)
                for part in (
                    _dict(asset.get("color")).get("name"),
                    asset.get("year"),
                    asset.get("make"),
                    asset.get("model"),
                )
                if part
            )
            for asset in _dicts(call.get("assets"))
        )
    )
    if not any(_squash(word) in vehicles for word in HEAVY_VEHICLE_WORDS):
        return False
    notes = str(call.get("notes") or "")
    cash_paid = sum(
        _amount(payment.get("amount"))
        for payment in _dicts(call.get("payments"))
        if payment.get("type") == 0 and not payment.get("isVoid")
    )
    normal = (
        _CASH_WORD.search(po)
        or _CASH_WORD.search(notes)
        or _NONCASH_PO.search(po)
        or cash_paid > 0.005
    )
    return not normal


def _kind(call):
    if _dict(call.get("status")).get("id") == CANCELLED:
        return CALLED_OFF
    if is_motor_club(call):
        return CLUB_JOB
    return RENTAL if is_heavy_equipment(call) else OTHER_JOB


def one_kind(tags):
    """The tags with only the most telling Towbook kind among them kept.

    A contact can be written from several rows, or several reads: once they rent, they are not also
    "motor club" or "cancelled only".
    """
    return set(tags) - set([kind for kind in KIND_TAGS if kind in tags][1:])


def _amount(value):
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _machine(call):
    assets = _dicts(call.get("assets"))
    if not assets:
        return ""
    parts = (assets[0].get("year"), assets[0].get("make"), assets[0].get("model"))
    return _safe(" ".join(str(part) for part in parts if part))


def _stamp(call):
    """When the job was done, as Towbook writes it."""
    return str(
        call.get("completionTime")
        or call.get("destinationArrivalTime")
        or call.get("createDate")
        or ""
    )


def _address(contact):
    state_zip = " ".join(filter(None, (_safe(contact.get("state")), _text(contact.get("zip")))))
    parts = (_safe(contact.get("address")), _safe(contact.get("city")), state_zip)
    address = ", ".join(filter(None, parts))
    return f"Address: {address}" if address else ""


@dataclass
class _Person:
    row: dict
    number: str = ""  # the last ten digits of the phone the person is known by
    words: frozenset = frozenset()  # of every name they were listed under
    firsts: set = field(default_factory=set)  # the word each of those names began with
    us_phone: bool = False  # the row's phone reads as a whole US number
    street: bool = False  # the row's address has a street
    latest: int = 0  # the place of their latest line among all lines
    call: int = 0  # the last call counted for them
    kind: int = CALLED_OFF  # the most telling of their calls


class _People:
    """One customer per person, not per number: a jobsite or office phone has several.

    Two lines are one customer when they share the phone number, or one of them has no number and
    they share the email, and neither the names nor the emails speak against it.
    """

    def __init__(self):
        self.all, self.numbers, self.emails = [], {}, {}
        self.lines = 0

    @staticmethod
    def _fits(person, names, email):
        if email and person.row["Email"] and email != person.row["Email"].lower():
            return False
        words = frozenset(names)
        if not words or not person.words or words == person.words:
            return True
        # "Mike" can be "Mike Smith". "Mike" is not "Sara", "Mike Smith" is not "Mike Jones", and
        # "Jose for Mike" is not "Mike".
        return (words <= person.words or person.words <= words) and names[0] in person.firsts

    def take(self, number, email, names):
        """The person this line is about, new if no one fits."""
        same = self.numbers.get(number, []) if number else self.emails.get(email, [])
        found = [p for p in same if self._fits(p, names, email)]
        if not found and number and email:  # listed until now by the email alone
            found = [
                p
                for p in self.emails.get(email, [])
                if not p.number and self._fits(p, names, email)
            ]
        if found:
            person = max(found, key=lambda p: p.latest)
        else:
            person = _Person(dict.fromkeys(COLUMNS, "") | {"Jobs": 0, "Rental": "No"})
            self.all.append(person)
        self.lines += 1
        person.latest = self.lines
        return person

    def know(self, person, number, email):
        """Remember what the person can be found by."""
        person.number = person.number or number
        for index, key in ((self.numbers, person.number), (self.emails, email)):
            if key and person not in index.setdefault(key, []):
                index[key].append(person)


_CONTACT_KEYS = (
    "name",
    "phone",
    "email",
    "address",
    "city",
    "state",
    "zip",
    "isProblemCustomer",
)
_TIMES = ("createDate", "completionTime", "destinationArrivalTime")


def _words(name):
    """The words of a name in order. "Mike's" is one word, and not "Mike"."""
    return re.findall(r"\w+(?:'\w+)*", name.lower().replace("\u2019", "'"))


def slim(call):
    """A call cut down to what customers() and the pager read, to hold nothing else in memory.

    Licence numbers, contact notes, card data and the other attributes are dropped here, as the
    page arrives. Of the call's notes only the fact that they say cash is kept.
    """
    return {
        "id": call["id"],
        "status": {"id": _dict(call.get("status")).get("id")},
        "account": {"company": _dict(call.get("account")).get("company")},
        "reason": {"name": _dict(call.get("reason")).get("name")},
        "purchaseOrderNumber": call.get("purchaseOrderNumber"),
        "attributes": [
            {"attributeId": 4, "value": item.get("value")}
            for item in _dicts(call.get("attributes"))
            if item.get("attributeId") == 4
        ],
        "assets": [
            {
                "color": {"name": _dict(asset.get("color")).get("name")},
                "year": asset.get("year"),
                "make": asset.get("make"),
                "model": asset.get("model"),
            }
            for asset in _dicts(call.get("assets"))
        ],
        "notes": "cash" if _CASH_WORD.search(str(call.get("notes") or "")) else "",
        "contacts": [
            {key: contact.get(key) for key in _CONTACT_KEYS}
            for contact in _dicts(call.get("contacts"))
        ],
        "payments": [
            {"type": 0, "amount": payment.get("amount"), "isVoid": payment.get("isVoid")}
            for payment in _dicts(call.get("payments"))
            if payment.get("type") == 0
        ],
        **{key: call.get(key) for key in _TIMES},
    }


def customers(calls, date_from: date, date_to: date, *, rentals_only=True):
    """(rows, counts): one row per customer, and what was done with the calls.

    Without `rentals_only` every call in the dates counts, motor-club and cancelled ones too.
    """
    counts = dict.fromkeys(
        ("read", "outside_dates", "cancelled", "motor_club", "not_rental", "no_contact", "used"), 0
    )
    wanted = []
    for call in calls:
        day = day_of(_stamp(call))
        counts["read"] += 1
        if day is None or not date_from <= day <= date_to:
            counts["outside_dates"] += 1
            continue
        kind = _kind(call)
        if rentals_only and kind != RENTAL:
            counts[LEFT_OUT[kind]] += 1
            continue
        wanted.append((kind, _stamp(call), call.get("id") or 0, day, call))
    # The least telling calls first, then oldest first: a rental's details win over a tow's, and of
    # two alike the latest job's.
    wanted.sort(key=lambda item: (-item[0], item[1], item[2]))
    people = _People()
    for turn, (kind, _, _, day, call) in enumerate(wanted, 1):
        job = {
            "Account": _safe(_account(call)),
            "Reason": _safe(_dict(call.get("reason")).get("name")),
            "Equipment": _machine(call),
            "Last job": day.isoformat(),
        }
        used = False
        for contact in _dicts(call.get("contacts")):
            name, phone = _safe(contact.get("name")), _number(contact.get("phone"))
            email = _safe(contact.get("email"))
            email = email if "@" in email else ""  # "n/a" is not an address
            number = _digits(phone.partition(" ext ")[0])[-10:]
            if not (number or email):
                continue
            used = True
            names = _words(name)
            words = frozenset(names)
            person = people.take(number, email.lower(), names)
            latest = {"Name": name, "Phone": phone, "Email": email, "Note": _address(contact)}
            # A later job's lesser details do not replace fuller ones.
            us_phone = bool(_US_NUMBER.fullmatch(phone.partition(" ext ")[0]))
            street = bool(_safe(contact.get("address")))
            if words < person.words:
                del latest["Name"]  # "Mike" after "Mike Smith"
            if person.us_phone and not us_phone:
                del latest["Phone"]  # a mistyped number after a whole one
            if person.street and not street:
                del latest["Note"]  # only a state or a ZIP after a street
            person.words |= words
            person.firsts.update(names[:1])
            person.us_phone |= us_phone
            person.street |= street
            person.row.update({column: value for column, value in latest.items() if value})
            person.row.update(job)
            people.know(person, number, person.row["Email"].lower())
            person.kind = min(person.kind, kind)
            if person.call != turn:  # listed twice on one call is one job
                person.call = turn
                person.row["Jobs"] += int(kind != CALLED_OFF)
            if kind == RENTAL:
                person.row["Rental"] = "Yes"
            if contact.get("isProblemCustomer") is True:
                person.row["Tags"] = PROBLEM_TAG
        counts["used" if used else "no_contact"] += 1
    # Who rents first, then the latest job first: where two rows share a number, the import makes
    # the contact from the first of them and asks about the others.
    found = sorted(people.all, key=lambda p: (p.row["Name"].lower(), p.row["Phone"]))
    found.sort(key=lambda p: p.row["Last job"], reverse=True)
    found.sort(key=lambda p: p.kind)
    for person in found:
        tags = (KIND_TAGS[person.kind], person.row["Tags"])
        person.row["Tags"] = ", ".join(filter(None, tags))
    rows = [person.row for person in found]
    counts["customers"] = len(rows)
    counts["with_phone"] = sum(bool(row["Phone"]) for row in rows)
    counts["with_email"] = sum(bool(row["Email"]) for row in rows)
    return rows, counts


def to_csv(rows):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()
