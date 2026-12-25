"""The writers of phones and emails, of Do not contact, and of merges.

A contact marked Do not contact has every address opted out, including any added later.
"""

from django.db import transaction
from django.utils import timezone

from apps.consent import services as consent
from apps.consent.models import Suppression
from apps.core import activity
from apps.imports.models import ImportRow
from apps.leads.models import Lead

from .models import Contact, ContactMethod


def locked(contact_id):
    """The contact as it now is, one writer at a time: one merged away stands for the one kept."""
    contact = Contact.objects.select_for_update().get(pk=contact_id)
    while contact.merged_into_id:
        contact = Contact.objects.select_for_update().get(pk=contact.merged_into_id)
    return contact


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
    contact = method.contact = locked(method.contact_id)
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
    contact = locked(contact.pk)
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
    contact = locked(contact.pk)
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


class CannotMerge(Exception):
    pass


@transaction.atomic
def merge(winner, loser, actor):
    """Make one contact of two. Returns the one kept.

    Phones, emails, leads, tags and groups move to `winner`, which also takes what it lacks from
    `loser` and the earlier Do not contact of the two. `loser` stays, hidden. Consent history and
    opt-outs belong to addresses and are not touched: history is found through merged_into.
    """
    if winner.pk == loser.pk:
        raise CannotMerge("Choose two different contacts.")
    pair = Contact.objects.select_for_update().filter(pk__in=[winner.pk, loser.pk]).order_by("pk")
    found = {contact.pk: contact for contact in pair}  # locked in one order, so no deadlock
    winner, loser = found[winner.pk], found[loser.pk]
    if winner.merged_into_id or loser.merged_into_id:
        raise CannotMerge("One of these contacts has already been merged.")

    has_primary = set(winner.methods.filter(is_primary=True).values_list("kind", flat=True))
    for method in loser.methods.order_by("pk"):
        method.contact = winner
        method.is_primary = method.is_primary and method.kind not in has_primary
        method.save(update_fields=["contact", "is_primary"])
    for kind in ContactMethod.Kind.values:
        _keep_one_primary(winner.pk, kind)

    ImportRow.objects.filter(contact=loser).update(contact=winner)  # for the conflicts screen
    Lead.objects.filter(contact=loser).update(contact=winner)

    winner.tags.add(*loser.tags.all())
    loser.tags.clear()
    for group in loser.groups.all():
        group.members.add(winner)
        group.members.remove(loser)

    for field in ("first_name", "last_name", "company"):
        if not getattr(winner, field):
            setattr(winner, field, getattr(loser, field))
    winner.notes = "\n\n".join(note for note in (winner.notes, loser.notes) if note)
    marked = [contact for contact in (winner, loser) if contact.do_not_contact_at]
    if marked:
        first = min(marked, key=lambda contact: contact.do_not_contact_at)
        winner.do_not_contact_at = first.do_not_contact_at
        winner.do_not_contact_by = first.do_not_contact_by
    winner.save()

    loser.merged_into = winner
    loser.save(update_fields=["merged_into", "updated_at"])
    for earlier in loser.merged_from.all():  # keep every merged contact one step from its keeper
        earlier.merged_into = winner
        earlier.save(update_fields=["merged_into", "updated_at"])
    if winner.do_not_contact_at:
        for method in winner.methods.order_by("kind", "value"):
            _opt_out(winner, method, actor)
    activity.log("contact.merged", actor=actor, obj=winner, merged=loser.pk)
    return winner
