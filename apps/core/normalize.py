"""Phone and email normalisation, the only one (backend.md section 4).

No Django import: chatengine uses this module. Input that does not normalise gives None (or no
numbers); the caller keeps what was typed and flags it.
"""

import re
import unicodedata
from dataclasses import dataclass

import phonenumbers
from email_validator import EmailNotValidError, validate_email

_SPREADSHEET_FLOAT = re.compile(r"(\+?\d+)\.0+")
_NOT_TEXTABLE = (
    phonenumbers.PhoneNumberType.TOLL_FREE,
    phonenumbers.PhoneNumberType.PREMIUM_RATE,
)


@dataclass(frozen=True)
class Phone:
    e164: str
    extension: str = ""


def _text(value):
    """A spreadsheet cell or typed text as NFKC, with a float such as 9045550112.0 made whole."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = unicodedata.normalize("NFKC", str(value)).strip()
    whole = _SPREADSHEET_FLOAT.fullmatch(text)
    return whole[1] if whole else text


def _phone(number):
    return Phone(
        phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164),
        number.extension or "",
    )


def _valid_number(value):
    try:
        number = phonenumbers.parse(_text(value), "US")
    except phonenumbers.NumberParseException:
        return None
    return number if phonenumbers.is_valid_number(number) else None


def phone(value):
    """The one number that `value` is, or None."""
    number = _valid_number(value)
    return _phone(number) if number else None


def phones(value):
    """Every valid number in a cell that may hold several, each once, in order."""
    matches = phonenumbers.PhoneNumberMatcher(_text(value), "US")
    return list(dict.fromkeys(_phone(match.number) for match in matches))


def textable(value):
    """A US number that is neither toll-free nor premium.

    US mobiles and landlines cannot be told apart, so both count.
    """
    number = _valid_number(value)
    return (
        number is not None
        and phonenumbers.region_code_for_number(number) == "US"
        and phonenumbers.number_type(number) not in _NOT_TEXTABLE
    )


def email(value):
    """The address as stored: trimmed and case-folded, dots and +tags kept. None if invalid."""
    text, previous = str(value or ""), None
    while text != previous:
        previous = text
        text = text.strip().strip("<>").rstrip(".,;")
        if text[:7].lower() == "mailto:":
            text = text[7:]
    try:
        return validate_email(text, check_deliverability=False).normalized.casefold()
    except EmailNotValidError:
        return None


# An address that may show the chat: a host, perhaps with http(s), *. and a port, and no path.
SITE = re.compile(r"(https?://)?(\*\.)?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*(:[0-9]{1,5})?")
# A domain that can receive mail.
DOMAIN = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}")
