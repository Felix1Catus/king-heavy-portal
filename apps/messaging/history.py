"""The texts and emails on record for one contact. Reading only."""

from django.db.models import Q

from .models import Message


def messages_for(contact):
    """Those to the contact's addresses, and any that name it or one merged into it.

    Our own alerts and test sends are not part of a customer's history.
    """
    names = [contact.pk, *contact.merged_from.values_list("pk", flat=True)]
    found = Q(contact_id__in=names)
    for method in contact.methods.all():
        found |= Q(channel=method.channel, to_address=method.value)
    ours = (Message.Category.STAFF, Message.Category.TEST)
    return Message.objects.filter(found).exclude(category__in=ours)
