"""Provider reports are written down before they are acted on (backend.md section 9), so that one
which fails is done again instead of being lost.
"""

import hashlib
import logging
from dataclasses import asdict
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from . import handlers, inbound
from .handlers import InboundEvent, StatusEvent
from .models import ProviderEvent

logger = logging.getLogger(__name__)

INBOUND, STATUS = "inbound", "status"


def take(event, raw):
    """Keep `event`, which arrived as the bytes `raw`, then act on it. Commits before acting, so
    call it outside a transaction."""
    # PostgreSQL refuses a NUL character: one must not lose a message, least of all a STOP.
    payload = {
        name: value.replace("\x00", "") if isinstance(value, str) else value
        for name, value in asdict(event).items()
    }
    if payload.get("received_at"):
        payload["received_at"] = payload["received_at"].isoformat()
    row, _ = ProviderEvent.objects.get_or_create(
        provider=event.provider,
        event_key=hashlib.sha256(raw).hexdigest(),
        defaults={
            "provider_id": payload["provider_id"][:100],
            "event_type": INBOUND if isinstance(event, InboundEvent) else STATUS,
            "payload": payload,
        },
    )
    try:
        process(row.pk)
    except Exception as error:  # reprocess_events tries again; never the content in a log
        logger.error("provider event %s: %s", row.pk, type(error).__name__)


@transaction.atomic
def process(pk):
    """Act on a stored event once."""
    row = ProviderEvent.objects.select_for_update().filter(pk=pk, processed_at=None).first()
    if row is None:
        return
    if row.event_type == INBOUND:
        payload = dict(row.payload)
        # When it arrived, not when it is acted on: a retry must not pass for something newer.
        received = payload.get("received_at")
        payload["received_at"] = datetime.fromisoformat(received) if received else row.received_at
        inbound.on_inbound(InboundEvent(**payload))
    else:
        handlers.on_status(StatusEvent(**row.payload))
    row.processed_at = timezone.now()
    row.save(update_fields=["processed_at"])
