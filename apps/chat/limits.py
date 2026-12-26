"""Rate limits for the public chat (chat.md section 5). The counts are rows in core.RateCounter."""

import ipaddress
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.db import connection
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.core import normalize
from apps.core.models import RateCounter
from chatengine import engine
from chatengine.types import Answer

from .models import ChatSession

KEPT = timedelta(days=2)  # longer than any window below

BUMP = """
INSERT INTO core_ratecounter (key, window_start, n) VALUES (%s, %s, 1)
ON CONFLICT (key, window_start) DO UPDATE SET n = core_ratecounter.n + 1
RETURNING n
"""


def bump(key, since):
    """Count one more in the window that began at `since`. Returns the count."""
    with connection.cursor() as cursor:
        cursor.execute(BUMP, [key, since])
        return cursor.fetchone()[0]


def over(key, seconds, most):
    """Count this one; true if there are now more than `most` in the current window."""
    now = int(timezone.now().timestamp())
    since = datetime.fromtimestamp(now - now % seconds, UTC)
    return bump(f"{key}.{seconds}", since) > most


def address_key(ip):
    """A visitor's address as a counter key: hashed, and an IPv6 one by its /64."""
    try:
        address = ipaddress.ip_address(ip)
        if address.version == 6:
            address = ipaddress.ip_network(f"{address}/64", strict=False).network_address
    except ValueError:
        address = "unknown"
    return salted_hmac("chat.limit", str(address), algorithm="sha256").hexdigest()[:32]


def too_many_for_number(event, session_pk=None):
    """One phone number is taken in only so many chats a day."""
    if not isinstance(event, Answer):
        return False
    # Read as the engine reads it, or padding the number would slip past the limit.
    text = engine.typed_text(event.text)
    if len(text) > 60:
        return False
    number = normalize.phone(text)
    if number is None:
        return False
    since = datetime.now(UTC) - timedelta(days=1)
    others = ChatSession.objects.filter(phone=number.e164, created_at__gte=since)
    return others.exclude(pk=session_pk).count() >= settings.CHAT_SESSIONS_PER_PHONE_DAY


def count(key, since):
    row = RateCounter.objects.filter(key=key, window_start=since).first()
    return row.n if row else 0


def purge():
    RateCounter.objects.filter(
        key__startswith="chat.", window_start__lt=timezone.now() - KEPT
    ).delete()
