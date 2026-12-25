"""The customer lines of Towbook calls, as a spreadsheet for the import screens. No database here.

Taken from a call: each contact's name, phone, email, address and problem-customer mark, and for
the person importing, the billing account, reason, machine and date. Nothing else is read into the
result: not the driver's licence a contact may carry, not the call's notes, attributes or
payments, which can hold card numbers.

Which calls are motor-club calls and which are heavy-equipment rentals is decided as the team's
"Towbook Reports" extension decides it (js/core.js).
"""

import csv
import io
import re
from datetime import date

from .client import day_of

COLUMNS = (
    "Name",
    "Phone",
    "Email",
    "Address",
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
# Card numbers as they are typed: unbroken, in fours, or 4-6-5.
_CARD = re.compile(
    r"(?<!\d)(?:\d{13,19}|\d{4}([ -])\d{4}\1\d{4}\1\d{1,7}|\d{4}([ -])\d{6}\2\d{5})(?!\d)"
)


def _luhn(digits):
    total = 0
    for index, digit in enumerate(reversed(digits)):
        value = int(digit) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def has_card_number(text):
    return any(_luhn(re.sub(r"\D", "", match.group())) for match in _CARD.finditer(text))


def _text(value):
    """One line of plain text, or "" for what is not text or holds a card number."""
    if not isinstance(value, str):
        return ""
    line = " ".join(_CONTROL.sub(" ", value).split())[:CELL]
    return "" if has_card_number(line) else line


def _safe(value):
    """Text that a spreadsheet will not take for a formula."""
    return _text(value).lstrip("=+-@ ")


def _number(value):
    """A phone number as typed: it may begin with "+"."""
    return _text(value).lstrip("=@ ")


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


def _amount(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _machine(call):
    assets = _dicts(call.get("assets"))
    if not assets:
        return ""
    parts = (assets[0].get("year"), assets[0].get("make"), assets[0].get("model"))
    return _safe(" ".join(str(part) for part in parts if part))


def _call_day(call):
    return day_of(
        call.get("completionTime") or call.get("destinationArrivalTime") or call.get("createDate")
    )


def _address(contact):
    state_zip = " ".join(filter(None, (_safe(contact.get("state")), _text(contact.get("zip")))))
    parts = (_safe(contact.get("address")), _safe(contact.get("city")), state_zip)
    return ", ".join(filter(None, parts))


def _identity(phone, email):
    """What makes two lines one customer here. The import merges further by phone or email."""
    digits = re.sub(r"\D", "", phone)
    return (digits[-10:] if len(digits) >= 7 else "", email.lower() if "@" in email else "")


def customers(calls, date_from: date, date_to: date, *, rentals_only=True):
    """(rows, counts): one row per customer, and what was done with the calls."""
    counts = dict.fromkeys(
        ("read", "outside_dates", "cancelled", "motor_club", "not_rental", "no_contact", "used"), 0
    )
    people = {}
    dated = sorted(((_call_day(call), call) for call in calls), key=lambda pair: str(pair[0] or ""))
    for day, call in dated:  # oldest first, so that the latest job's details win
        counts["read"] += 1
        if day is None or not date_from <= day <= date_to:
            counts["outside_dates"] += 1
            continue
        if _dict(call.get("status")).get("id") == CANCELLED:
            counts["cancelled"] += 1
            continue
        if is_motor_club(call):
            counts["motor_club"] += 1
            continue
        rental = is_heavy_equipment(call)
        if rentals_only and not rental:
            counts["not_rental"] += 1
            continue
        job = {
            "Account": _safe(_account(call)),
            "Reason": _safe(_dict(call.get("reason")).get("name")),
            "Equipment": _machine(call),
            "Last job": day.isoformat(),
        }
        seen = set()  # the same contact twice on one call counts as one job
        for contact in _dicts(call.get("contacts")):
            name, phone = _safe(contact.get("name")), _number(contact.get("phone"))
            email = _safe(contact.get("email"))
            key = _identity(phone, email)
            if key == ("", "") or key in seen:
                continue
            seen.add(key)
            person = people.setdefault(
                key, dict.fromkeys(COLUMNS, "") | {"Jobs": 0, "Rental": "No"}
            )
            latest = {"Name": name, "Phone": phone, "Email": email, "Address": _address(contact)}
            person.update({column: value for column, value in latest.items() if value})
            person.update(job)
            person["Jobs"] += 1
            if rental:
                person["Rental"] = "Yes"
            if contact.get("isProblemCustomer") is True:
                person["Tags"] = PROBLEM_TAG
        counts["used" if seen else "no_contact"] += 1
    rows = sorted(people.values(), key=lambda row: (row["Name"].casefold(), row["Phone"]))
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
