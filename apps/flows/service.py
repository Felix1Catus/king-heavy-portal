"""The draft flow's one writer (chat.md sections 7 and 9).

Every change locks the flow row, refuses a stale `rev` and does its work in one transaction.
Published versions are only ever added, so a chat in progress stays on the one it began on.
"""

import copy
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.roles import ROLE_NAMES
from apps.chat.models import ChatSession
from apps.chat.service import catalog
from apps.core import activity
from apps.core.models import SiteSettings
from apps.messaging.models import Template
from chatengine import edits
from chatengine.check import ERROR, Team, check
from chatengine.check import Template as VisitorTemplate

from .models import Flow, FlowEdit, FlowPresence, FlowVersion

HISTORY = 100  # undo steps kept for each person
PRESENT = timedelta(seconds=45)  # the editor pings every 15 seconds

NOTHING_TO_UNDO = "There is nothing to undo."
NOTHING_TO_REDO = "There is nothing to redo."
NOTHING_NEW = "Nothing has changed since version {}, so there is nothing to publish."
ALREADY_LIVE = "Visitors already see this version. Your unpublished changes were replaced."
DRAFT_ONLY = (
    "Version {} has problems today, so it was loaded for you to fix and was not published. "
    "Visitors still see the version they saw before."
)
ADMIN_RESTORE = "This old version sends to a typed-in address, so only an Admin can restore it."


class Stale(Exception):
    """The draft moved on since the caller read it. Carries the flow as it is now."""

    def __init__(self, flow):
        super().__init__("stale")
        self.flow = flow


class Refused(Exception):
    """Not allowed. The message is shown to the user as is."""


def may_set_custom(user):
    return user.has_perm("accounts.custom_recipient")


def display_name(user):
    if user is None:
        return "Someone"
    return user.get_full_name() or user.email


# What publishing is checked against.


def team():
    """Who and what an action can send to today: active staff accounts only."""
    staff = User.objects.filter(is_active=True, is_staff=True)
    users = set()
    for pk, email in staff.values_list("pk", "email"):
        users |= {str(pk), email}
    roles = {name: staff.filter(groups__name=name).count() for name in ROLE_NAMES}
    site = SiteSettings.load()
    tested = site.alert_main_number and site.alert_main_number_tested_at
    templates = {
        str(t.pk): VisitorTemplate(t.channel, t.body)
        for t in Template.objects.filter(category=Template.Category.VISITOR)
    }
    return Team(
        users=frozenset(users),
        roles=roles,
        main_number=site.alert_main_number if tested else "",
        templates=templates,
    )


def issues(graph, cat=None):
    return check(graph, cat or catalog(), team())


def is_dirty(flow, graph=None):
    """Whether the draft (or `graph`) differs from what visitors see."""
    if flow.published is None:
        return True
    return bool(edits.diff(flow.published.graph, graph or flow.draft))


# Changing the draft.


def _lock(flow_id, rev):
    """The flow, locked until the transaction ends. Stale if `rev` is not current."""
    flow = Flow.objects.select_for_update().get(pk=flow_id)
    if rev != flow.draft_rev:
        raise Stale(flow)
    return flow


def _set_draft(flow, graph, user):
    flow.draft = graph
    flow.draft_rev += 1
    flow.edited_by, flow.edited_at = user, timezone.now()
    flow.save(update_fields=["draft", "draft_rev", "edited_by", "edited_at"])


def _remember(flow, user, changes):
    """One more undo step. A new edit ends this person's redo."""
    mine = FlowEdit.objects.filter(flow=flow, user=user)
    mine.filter(undone=True).delete()
    FlowEdit.objects.create(flow=flow, user=user, changes=changes)
    old = mine.order_by("-pk").values_list("pk", flat=True)[HISTORY:]
    mine.filter(pk__in=list(old)).delete()


@transaction.atomic
def change(flow_id, rev, op, data, user):
    """One edit, undo or redo. Returns (flow, notice, step to show or None to leave it)."""
    flow = _lock(flow_id, rev)
    if op in ("undo", "redo"):
        return flow, _travel(flow, user, op), None
    try:
        edit = edits.apply(flow.draft, op, data, allow_custom=may_set_custom(user))
    except edits.GraphError as error:
        return flow, str(error), None
    if edit.changes:
        _remember(flow, user, edit.changes)
        _set_draft(flow, edit.graph, user)
    return flow, "", edit.selected


def _travel(flow, user, direction):
    """Undo or redo this person's own last change. Returns what to tell them."""
    undo = direction == "undo"
    mine = FlowEdit.objects.filter(flow=flow, user=user, undone=not undo)
    # Undo takes the newest; redo the one undone last, which is the oldest of the undone.
    entry = mine.order_by("-pk" if undo else "pk").first()
    if entry is None:
        return NOTHING_TO_UNDO if undo else NOTHING_TO_REDO
    step = edits.undo if undo else edits.redo
    try:
        graph = step(flow.draft, entry.changes, allow_custom=may_set_custom(user))
    except edits.GraphError as error:
        # It cannot apply for this person, and left there it would block every older one.
        entry.delete()
        if str(error) == edits.ADMIN_ONLY:
            return f"{error} It was taken off your {direction} list."
        return str(error)
    entry.undone = undo
    entry.save(update_fields=["undone"])
    _set_draft(flow, graph, user)
    return ""


def _replace(flow, graph, user):
    """Put a whole graph in the draft, as one undoable change."""
    graph = copy.deepcopy(graph)
    graph["next"] = max(graph["next"], flow.draft["next"])  # ids are never used twice
    changes = edits.diff(flow.draft, graph)
    if changes:
        _remember(flow, user, changes)
        _set_draft(flow, graph, user)
    return graph


@transaction.atomic
def discard(flow_id, rev, user):
    """The draft goes back to what visitors see. It can be undone."""
    flow = _lock(flow_id, rev)
    if flow.published is not None:
        _replace(flow, flow.published.graph, user)
    return flow


# Publishing.


def _new_version(flow, user, note, restored_from=None):
    last = flow.versions.aggregate(Max("number"))["number__max"] or 0
    version = FlowVersion.objects.create(
        flow=flow,
        number=last + 1,
        graph=flow.draft,
        note=note[: FlowVersion._meta.get_field("note").max_length],
        published_by=user,
        restored_from=restored_from,
    )
    flow.published = version
    flow.save(update_fields=["published"])
    return version


@transaction.atomic
def publish(flow_id, rev, note, request):
    """Returns (flow, the new version or None, issues). An error among them blocks it."""
    flow = _lock(flow_id, rev)
    found = issues(flow.draft)
    if any(i.level == ERROR for i in found) or not is_dirty(flow):
        return flow, None, found
    version = _new_version(flow, request.user, note)
    activity.log(
        "flow.published", request=request, obj=version, number=version.number, note=version.note
    )
    return flow, version, found


@transaction.atomic
def restore(flow_id, rev, number, request):
    """An old version again. Returns (flow, the new version or None, issues).

    Clean against today's catalog: published as a new version. With errors: loaded into the draft
    only. FlowVersion.DoesNotExist for a number this flow does not have.
    """
    flow = _lock(flow_id, rev)
    old = flow.versions.get(number=number)
    user = request.user
    if not may_set_custom(user):
        _check_known_custom(flow, old.graph)
    graph = _replace(flow, old.graph, user)
    found = issues(graph)
    version = None
    if not any(i.level == ERROR for i in found) and is_dirty(flow, graph):
        version = _new_version(flow, user, f"Restored from v{old.number}", restored_from=old)
    activity.log(
        "flow.restored",
        request=request,
        obj=version or old,
        restored=old.number,
        published=version.number if version else None,
    )
    return flow, version, found


def _custom_actions(graph):
    return [
        action
        for step in graph["steps"]
        for holder in (step, *step["buttons"])
        for action in holder.get("actions", [])
        if action.get("to", {}).get("kind") == "custom"
    ]


def _check_known_custom(flow, graph):
    """A Manager may not bring back a typed-in address that is in neither draft nor live flow."""
    known = _custom_actions(flow.draft)
    if flow.published:
        known += _custom_actions(flow.published.graph)
    if any(action not in known for action in _custom_actions(graph)):
        raise Refused(ADMIN_RESTORE)


def versions(flow):
    """Newest first, each with the chats still open on it."""
    open_chats = dict(
        ChatSession.objects.filter(
            flow_version__flow=flow,
            status=ChatSession.Status.OPEN,
            expires_at__gt=timezone.now(),
        )
        .values_list("flow_version")
        .annotate(Count("pk"))
    )
    return [
        {
            "number": v.number,
            "note": v.note,
            "publishedAt": v.published_at.isoformat(),
            "by": display_name(v.published_by) if v.published_by else "",
            "restoredFrom": v.restored_from.number if v.restored_from else None,
            "current": v.pk == flow.published_id,
            "openChats": open_chats.get(v.pk, 0),
        }
        for v in flow.versions.select_related("published_by", "restored_from").order_by("-number")
    ]


# Who is editing.


def others(flow, user):
    """The names of the other people with this flow's editor open."""
    seen = (
        FlowPresence.objects.filter(flow=flow, seen_at__gt=timezone.now() - PRESENT)
        .exclude(user=user)
        .select_related("user")
        .order_by("user__email")
    )
    return [display_name(p.user) for p in seen]


def ping(flow, user):
    now = {"seen_at": timezone.now()}
    FlowPresence.objects.update_or_create(flow=flow, user=user, defaults=now)
    return others(flow, user)
