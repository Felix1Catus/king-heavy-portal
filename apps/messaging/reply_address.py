"""reply+{message}.{signature}@domain: the address a customer's email answer comes back to, so that
it is tied to the message it answers even when they write from another mailbox (task D8).
The domain is Company settings' reply domain; while it is empty, no such address is used.
"""

import re

from django.utils.crypto import constant_time_compare, salted_hmac

_ADDRESS = re.compile(r"reply\+(\d{1,18})\.([0-9a-f]{16})@", re.IGNORECASE)


def _sign(pk):
    return salted_hmac("messaging.reply", str(pk), algorithm="sha256").hexdigest()[:16]


def make(pk, domain):
    domain = domain.strip().lstrip("@").casefold()
    return f"reply+{pk}.{_sign(pk)}@{domain}" if domain else ""


def read(to):
    """The message an address was made for, or None when it is not one of ours."""
    found = _ADDRESS.search(str(to))
    if found and constant_time_compare(found[2].casefold(), _sign(int(found[1]))):
        return int(found[1])
    return None
