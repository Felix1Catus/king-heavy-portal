"""The writers of phones and emails."""

from django.db import transaction

from .models import Contact, ContactMethod


def _keep_one_primary(contact_id, kind):
    methods = ContactMethod.objects.filter(contact_id=contact_id, kind=kind)
    if not methods.filter(is_primary=True).exists() and (first := methods.order_by("pk").first()):
        first.is_primary = True
        first.save(update_fields=["is_primary"])


@transaction.atomic
def save_method(method):
    """Store a new or changed phone or email (already cleaned). The first of a kind is primary."""
    Contact.objects.select_for_update().get(pk=method.contact_id)  # one writer per contact
    before = ContactMethod.objects.filter(pk=method.pk).first() if method.pk else None
    method.is_primary = not (
        ContactMethod.objects.filter(
            contact_id=method.contact_id, kind=method.kind, is_primary=True
        )
        .exclude(pk=method.pk)
        .exists()
    )
    method.save()
    if before and before.kind != method.kind:
        _keep_one_primary(method.contact_id, before.kind)
    return method


@transaction.atomic
def add_method(contact, kind, typed):
    """Give `contact` a phone or email. ValidationError if unreadable or already anyone's."""
    method = ContactMethod(contact=contact, kind=kind, value=typed)
    method.full_clean()
    return save_method(method)


@transaction.atomic
def delete_method(method):
    contact_id, kind = method.contact_id, method.kind
    method.delete()
    _keep_one_primary(contact_id, kind)
