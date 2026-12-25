"""The writers of phones and emails, and of Do not contact.

A contact marked Do not contact has every address opted out, including any added later.
"""

from django.db import transaction
from django.utils import timezone

from apps.consent import services as consent
from apps.consent.models import Suppression
from apps.core import activity

from .models import Contact, ContactMethod


def _locked(contact_id):
    """One writer per contact at a time."""
    return Contact.objects.select_for_update().get(pk=contact_id)


def _keep_one_primary(contact_id, kind):
    methods = ContactMethod.objects.filter(contact_id=contact_id, kind=kind)
    if not methods.filter(is_primary=True).exists() and (first := methods.order_by("pk").first()):
        first.is_primary = True
        first.save(update_fields=["is_primary"])


def _opt_out(contact, method, actor):
    consent.withdraw(
        method.channel,
        method.value,
        reason=Suppression.Reason.DO_NOT_CONTACT,
        scope=Suppression.Scope.ALL,
        source=consent.Source.STAFF,
        actor=actor,
        contact=contact,
    )


@transaction.atomic
def save_method(method, actor=None):
    """Store a new or changed phone or email (already cleaned). The first of a kind is primary."""
    contact = _locked(method.contact_id)
    before = ContactMethod.objects.filter(pk=method.pk).first() if method.pk else None
    method.is_primary = not (
        ContactMethod.objects.filter(contact=contact, kind=method.kind, is_primary=True)
        .exclude(pk=method.pk)
        .exists()
    )
    method.save()
    if before and before.kind != method.kind:
        _keep_one_primary(contact.pk, before.kind)
    if contact.do_not_contact_at:
        _opt_out(contact, method, actor)
    return method


@transaction.atomic
def add_method(contact, kind, typed, actor=None):
    """Give `contact` a phone or email. ValidationError if unreadable or already anyone's."""
    method = ContactMethod(contact=contact, kind=kind, value=typed)
    method.full_clean()
    return save_method(method, actor)


@transaction.atomic
def delete_method(method):
    """Remove it from the contact. An opt-out of the address stays."""
    contact_id, kind = method.contact_id, method.kind
    method.delete()
    _keep_one_primary(contact_id, kind)


@transaction.atomic
def do_not_contact(contact, actor):
    """Opt out every address of the contact, on both channels, now and as they are added."""
    contact = _locked(contact.pk)
    if contact.do_not_contact_at is None:
        contact.do_not_contact_at = timezone.now()
        contact.do_not_contact_by = actor
        contact.save(update_fields=["do_not_contact_at", "do_not_contact_by", "updated_at"])
        activity.log("contact.do_not_contact", actor=actor, obj=contact)
    for method in contact.methods.order_by("kind", "value"):  # one order, so no deadlock
        _opt_out(contact, method, actor)
    return contact


@transaction.atomic
def lift_do_not_contact(contact, actor, note):
    """An Admin, with a reason, undoes Do not contact. Consent does not come back with it."""
    if not actor.has_perm("accounts.manage_settings"):
        raise consent.CannotLift("Only an Admin may lift an opt-out.")
    if not note.strip():
        raise consent.CannotLift("Say why the opt-out is lifted.")
    contact = _locked(contact.pk)
    if contact.do_not_contact_at is None:
        return contact
    contact.do_not_contact_at = contact.do_not_contact_by = None
    contact.save(update_fields=["do_not_contact_at", "do_not_contact_by", "updated_at"])
    for method in contact.methods.order_by("kind", "value"):
        for row in Suppression.objects.active(method.channel, method.value).filter(
            reason=Suppression.Reason.DO_NOT_CONTACT
        ):
            consent.lift(row, consent.Source.STAFF, actor=actor, note=note)
    activity.log("contact.do_not_contact_lifted", actor=actor, obj=contact)
    return contact
