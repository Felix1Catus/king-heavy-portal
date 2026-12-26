"""One visitor's chat, what was said, and which actions have run (backend.md section 2).

The session holds no raw IP address and no secret: only hashes of the token and of the IP.
"""

import uuid

from django.db import models


class ChatSession(models.Model):
    class Channel(models.TextChoices):
        WEB = "web", "Website"
        MESSENGER = "messenger", "Messenger"

    class Status(models.TextChoices):
        OPEN = "open", "In progress"
        CONFIRMED = "confirmed", "Sent a request"
        HANDED_OVER = "handed_over", "Asked for a person"
        CLOSED = "closed", "Closed"
        EXPIRED = "expired", "Timed out"

    token_hash = models.CharField(max_length=64, unique=True)  # SHA-256 of the visitor's token
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    flow_version = models.ForeignKey(
        "flows.FlowVersion", on_delete=models.PROTECT, related_name="+"
    )
    state = models.JSONField()  # the engine's State
    status = models.CharField(max_length=11, choices=Status, default=Status.OPEN)
    channel = models.CharField(
        max_length=9, choices=Channel, default=Channel.WEB, db_default=Channel.WEB
    )
    phone = models.CharField(max_length=32, blank=True)
    email = models.CharField(max_length=254, blank=True)
    ip_hash = models.CharField(max_length=64, blank=True)
    page_url = models.CharField("page", max_length=2000, blank=True)
    tracking = models.JSONField(default=dict, blank=True)
    human_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField("started", auto_now_add=True)
    last_seen_at = models.DateTimeField()
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["status", "last_seen_at"], name="chatsession_status")]

    def __str__(self):
        return f"Chat {self.pk}"


class ChatMessage(models.Model):
    class Role(models.TextChoices):
        BOT = "bot", "Chat"
        VISITOR = "visitor", "Visitor"

    session = models.ForeignKey(ChatSession, on_delete=models.CASCADE, related_name="messages")
    n = models.PositiveIntegerField()
    role = models.CharField(max_length=7, choices=Role)
    step = models.CharField(max_length=20)
    text = models.TextField()
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["session", "n"]
        constraints = [models.UniqueConstraint(fields=["session", "n"], name="chatmessage_order")]

    def __str__(self):
        return f"{self.role}: {self.text[:50]}"


class ActionRun(models.Model):
    """An action of the flow that has run in a chat. The unique row stops a second run."""

    session = models.ForeignKey(ChatSession, on_delete=models.CASCADE, related_name="runs")
    action_id = models.CharField(max_length=20)
    ts = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["session", "action_id"], name="actionrun_once")
        ]

    def __str__(self):
        return f"{self.action_id} in chat {self.session_id}"
