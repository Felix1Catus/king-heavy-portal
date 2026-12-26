"""The consent on record for a lead: what each box said, and any opt-out since."""

from django.db.models import Q

from apps.consent.models import ConsentEvent, ConsentText, Suppression
from apps.core.models import Channel


def _addresses(lead):
    found = Q(pk__in=[])
    for channel, address in ((Channel.SMS, lead.phone), (Channel.EMAIL, lead.email)):
        if address:
            found |= Q(channel=channel, address=address)
    return found


def boxes_for(lead):
    """{box key: the latest event of that box}, from the lead's chat, else its phone and email."""
    boxes = ConsentEvent.objects.exclude(text=None).select_related("text")
    events = []
    if lead.chat_session_id:
        events = list(boxes.filter(chat_session_id=lead.chat_session_id))
    if not events:
        events = list(boxes.filter(_addresses(lead), action=ConsentEvent.Action.REQUESTED))
    latest = {}
    for event in sorted(events, key=lambda event: (event.occurred_at, event.pk)):
        latest[event.text.key] = event
    return {key: latest[key] for key in ConsentText.Key if key in latest}


def opt_outs_for(lead):
    """Opt-outs in force on the lead's phone or email."""
    return Suppression.objects.active().filter(_addresses(lead)).order_by("created_at", "pk")
