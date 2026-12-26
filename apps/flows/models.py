"""The chat flow and its published versions (backend.md section 2).

A draft may change at any time. A published version never does: chats in progress and leads
point at it. The model refuses here, and the database refuses too (migration 0002).

FlowEdit and FlowPresence are the editor's own: one person's undo history, and who is editing.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

CHAT = "chat"  # the key of the website chat's flow


class Immutable(Exception):
    """A published version stays as it is."""


def _now():
    # Whole seconds: saved test data keeps no finer time, and a reload must rewrite it exactly.
    return timezone.now().replace(microsecond=0)


class Flow(models.Model):
    key = models.SlugField(max_length=30, unique=True)
    name = models.CharField(max_length=100)
    draft = models.JSONField()
    draft_rev = models.PositiveIntegerField(default=0)  # a change from an older one is refused
    published = models.ForeignKey(
        "FlowVersion", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    edited_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name


class FlowVersion(models.Model):
    flow = models.ForeignKey(Flow, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    graph = models.JSONField()
    note = models.CharField(max_length=200, blank=True)
    published_at = models.DateTimeField(default=_now, editable=False)
    # PROTECT, not SET_NULL: emptying it would be a change to the row.
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    restored_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["flow", "-number"]
        constraints = [
            models.UniqueConstraint(fields=["flow", "number"], name="flowversion_number")
        ]

    def __str__(self):
        return f"{self.flow}, version {self.number}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise Immutable("A published version does not change. Publish a new one.")
        kwargs["force_insert"] = True  # never an update, whatever pk was given
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise Immutable("A published version is never deleted.")


class FlowEdit(models.Model):
    """One change one person made to the draft, for their own undo and redo (chat.md section 7).

    `changes` is chatengine.edits' record: the fields touched, before and after. `undone` marks the
    entries on that person's redo side.
    """

    flow = models.ForeignKey(Flow, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    changes = models.JSONField()
    undone = models.BooleanField(default=False)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["flow", "user", "undone"], name="flowedit_history")]

    def __str__(self):
        return f"edit {self.pk} of {self.flow_id} by {self.user_id}"


class FlowPresence(models.Model):
    """When each person's editor was last open on a flow."""

    flow = models.ForeignKey(Flow, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    seen_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["flow", "user"], name="flowpresence_one")]

    def __str__(self):
        return f"{self.user_id} on {self.flow_id}"
