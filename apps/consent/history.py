"""What is on record about one contact. Reading only."""

from django.db.models import Q

from .models import ConsentEvent, Suppression


def _addresses(contact):
    found = Q(pk__in=[])
    for method in contact.methods.all():
        found |= Q(channel=method.channel, address=method.value)
    return found


def events_for(contact):
    """Events about the contact's addresses, and any that name it or one merged into it."""
    names = [contact.pk, *contact.merged_from.values_list("pk", flat=True)]
    return (
        ConsentEvent.objects.filter(_addresses(contact) | Q(contact_id__in=names))
        .select_related("text")
        .order_by("-occurred_at", "-pk")
    )


def opt_outs_for(contact):
    return Suppression.objects.filter(_addresses(contact)).order_by("-created_at", "-pk")
