"""One row's mapped cells as the values the portal would store (backend.md sections 4 and 6).

No database here. What does not normalise is left out and flagged; the cell stays in the row's raw.
"""

import re

from apps.core import normalize

from .mapping import emails_in

_COMPANY = re.compile(
    r"\b(llc|inc|corp|corporation|company|ltd)\b|\bco\.(?!\w)|\bl\.l\.c", re.IGNORECASE
)
_LABELS = re.compile(r"\b(cell|phone|ph|tel|mobile|e-?mail|contact|call|text)\b", re.IGNORECASE)


def _phones(cell):
    """Each number in the cell as {value, typed}; `typed` keeps an extension."""
    found = normalize.phones(cell)
    if not found and (one := normalize.phone(cell)):
        found = [one]
    alone = len(found) == 1 and normalize.phone(cell) == found[0]
    return [
        {
            "value": number.e164,
            "typed": cell
            if alone
            else number.e164 + (f" ext. {number.extension}" if number.extension else ""),
        }
        for number in found
    ]


def _emails(cell):
    tokens = (t for t in re.split(r"[\s;,]+", cell) if "@" in t and len(t) <= 300)
    return [
        {"value": value, "typed": token} for token in tokens if (value := normalize.email(token))
    ]


def split_name(text):
    """(first, last, company) from "Ann Lee", "Lee, Ann" or a company's name."""
    text = " ".join(text.split())
    if _COMPANY.search(text):
        return "", "", text
    if "," in text:
        last, _, first = text.partition(",")
        return first.strip(), last.strip(), ""
    first, _, last = text.rpartition(" ")
    return (first, last, "") if first else (last, "", "")


def _name_in(text):
    """The name that free text such as "Ann Lee, cell 904-555-0100" begins with, or ""."""
    text = " ".join(word for word in text.split() if "@" not in word)  # without the addresses
    head = _LABELS.sub(" ", re.split(r"\d", text)[0])
    words = re.sub(r"[^\w'’.,-]|_", " ", head).strip(" .,-'’").split()
    return " ".join(words) if 0 < len(words) <= 4 else ""


def _add(found, more):
    """Append the addresses not already there."""
    seen = {item["value"] for item in found}
    found.extend(item for item in more if item["value"] not in seen)


def parse(cells, columns):
    """`cells` is {heading: text} in the sheet's column order, `columns` {heading key: target}.

    Returns the JSON kept as ImportRow.parsed, and the flags of values that could not be read.
    """
    person = {"first_name": "", "last_name": "", "company": ""}
    phones, emails, notes, tags, flags = [], [], [], [], []
    full_name = free_name = ""
    for heading, cell in cells.items():
        target = columns[heading.casefold()]
        if target in person:
            person[target] = person[target] or cell
        elif target == "full_name":
            full_name = full_name or cell
        elif target == "phone":
            found = _phones(cell)
            _add(phones, found)
            if not found:
                flags.append("invalid_phone")
        elif target == "email":
            found = _emails(cell)
            _add(emails, found)
            if not found:
                flags.append("invalid_email")
        elif target == "contact_text":
            _add(phones, _phones(cell))
            _add(emails, [{"value": value, "typed": value} for value in emails_in(cell)])
            free_name = free_name or _name_in(cell)
        elif target == "note" and cell not in notes:
            notes.append(cell)
        elif target == "tag":
            tags.extend(tag.strip()[:100] for tag in re.split(r"[,;]", cell) if tag.strip())

    # Name columns first, then a full name, then one found in free text.
    for text in (full_name, free_name):
        if text and not (person["first_name"] or person["last_name"]):
            first, last, company = split_name(text)
            person |= {"first_name": first, "last_name": last}
            person["company"] = person["company"] or company
    parsed = {
        "first_name": person["first_name"][:100],
        "last_name": person["last_name"][:100],
        "company": person["company"][:150],
        "phones": phones,
        "emails": emails,
        "notes": "\n".join(notes),
        "tags": list(dict.fromkeys(tags)),
    }
    return parsed, list(dict.fromkeys(flags))
