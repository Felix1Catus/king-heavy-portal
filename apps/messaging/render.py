"""Merge fields, the one renderer for templates and flow actions (backend.md section 9).

`{first_name}` or, with words to use when it is empty, `{first_name|there}`. Only the listed names
exist. Never str.format or Django templates: their syntax reaches attributes and code, and this
text is typed by staff and filled with what visitors typed.
"""

import re

# chat.md section 4.
FIELDS = (
    "first_name",
    "name",
    "phone",
    "machine",
    "attachments",
    "zip",
    "start",
    "end",
    "operator",
    "delivery",
    "lead_link",
    "email",
    "notes",
    "source",
)
_FIELD = re.compile(r"\{([a-z_]+)(?:\|([^{}|]*))?\}")


class MergeError(ValueError):
    pass


def check(text):
    """Raise MergeError on an unknown field or a bracket that is not part of a field."""
    for name, _ in _FIELD.findall(text):
        if name not in FIELDS:
            raise MergeError(f"{{{name}}} is not a field. The fields are: {', '.join(FIELDS)}.")
    if re.search(r"[{}]", _FIELD.sub("", text)):
        raise MergeError("A curly bracket is not part of a field such as {first_name|there}.")


def render(text, values):
    """`text` with each field filled from `values`. What is filled in is not read again."""
    check(text)
    return _FIELD.sub(lambda m: str(values.get(m[1]) or m[2] or ""), text)


def render_subject(text, values):
    """As `render`, on one line: a line break in a subject would start a new mail header."""
    return " ".join(render(text, values).split())
