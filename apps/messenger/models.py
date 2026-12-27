"""The Facebook Page's Messenger: its settings, who has written, what arrived and what goes back.

A person is known here by the id Meta gives them for this Page (the PSID). What they wrote is
kept in the chat's transcript; the copy that arrived from Meta is emptied once it has been used.
"""

import re

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class MessengerSettings(models.Model):
    """The single row."""

    class Mode(models.TextChoices):
        OFF = "off", "Off: the portal answers nobody"
        TESTERS = "testers", "Testers only: answer the people marked as testers"
        EVERYONE = "everyone", "Everyone who messages the Page"

    mode = models.CharField("who is answered", max_length=8, choices=Mode, default=Mode.OFF)
    greeting = models.CharField(
        "first line",
        max_length=300,
        blank=True,
        default=(
            "Hi! This is an automated assistant. Choose an option below, "
            "or tap Talk to a person at any time."
        ),
        help_text="Sent before the first question, so people know they are not typing to a person.",
    )
    page_id = models.CharField(
        "Facebook Page ID",
        max_length=32,
        blank=True,
        help_text="If set, messages for any other Page are ignored.",
    )
    quiet_hours = models.PositiveSmallIntegerField(
        "hours to stay quiet after a person takes over",
        default=24,
        validators=[MinValueValidator(1)],  # none would mean talking over the team
        help_text="When somebody on your team answers in the Page inbox, or the customer asks "
        "for a person, the portal stops answering for this long.",
    )
    alert_unfinished = models.BooleanField(
        "tell the team when someone stops before giving a phone number", default=True
    )

    class Meta:
        verbose_name = "Messenger settings"
        verbose_name_plural = "Messenger settings"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="messengersettings_single_row")
        ]

    def __str__(self):
        return "Messenger settings"

    def clean(self):
        self.page_id = self.page_id.strip()
        # A wrong id would make every message be ignored.
        if self.page_id and not re.fullmatch(r"[0-9]+", self.page_id):
            raise ValidationError({"page_id": "The Page ID is a number, not the Page's name."})

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class MessengerThread(models.Model):
    """One person's conversation with the Page."""

    psid = models.CharField("Messenger id", max_length=64, unique=True)
    session = models.ForeignKey(
        "chat.ChatSession", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Every chat this person has had, so that deleting them deletes the transcripts too.
    sessions = models.ManyToManyField("chat.ChatSession", blank=True, related_name="+")
    tester = models.BooleanField(default=False)
    # What is half done: boxes picked, a date without a time, answers not understood.
    pending = models.JSONField(default=dict, blank=True)
    # The ad or m.me link that brought them, kept until a chat starts.
    referral = models.JSONField(default=dict, blank=True)
    paused_until = models.DateTimeField("quiet until", null=True, blank=True)
    # A person is wanted and nobody has been seen to answer yet.
    needs_person = models.BooleanField("waiting for a person", default=False)
    stopped = models.BooleanField("asked us to stop", default=False)
    # The chat the team already knows was left unfinished, when it was last told anything, and
    # when it was last told that this person wants somebody. Only a reply from the team clears
    # the last one, so nothing the customer taps can have the team told again and again.
    told_session = models.PositiveBigIntegerField(null=True, blank=True, editable=False)
    told_at = models.DateTimeField(null=True, blank=True, editable=False)
    person_told_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField("first wrote", auto_now_add=True)
    last_in_at = models.DateTimeField("last wrote", null=True, blank=True)

    class Meta:
        verbose_name = "Messenger chat"
        ordering = ["-last_in_at", "-pk"]
        indexes = [models.Index(fields=["last_in_at"], name="messengerthread_last_in")]

    def __str__(self):
        return f"Messenger user …{self.psid[-6:]}"


class MessengerEvent(models.Model):
    """One thing Meta posted. The unique key stops a repeat delivery being acted on twice."""

    class Kind(models.TextChoices):
        MESSAGE = "message", "Message"
        POSTBACK = "postback", "Button"
        ECHO = "echo", "Sent from the Page"
        REFERRAL = "referral", "Opened from a link or ad"

    key = models.CharField(max_length=200, unique=True)
    thread = models.ForeignKey(MessengerThread, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=8, choices=Kind)
    data = models.JSONField(default=dict, blank=True)  # emptied once processed
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["received_at"], name="messengerevent_received")]

    def __str__(self):
        return f"{self.kind} {self.pk}"


class MessengerReply(models.Model):
    """A message waiting to go back, sent in order by its own job."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Waiting"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    thread = models.ForeignKey(MessengerThread, on_delete=models.CASCADE, related_name="replies")
    body = models.JSONField()  # the Send API's "message" object
    status = models.CharField(max_length=6, choices=Status, default=Status.QUEUED)
    error = models.CharField(max_length=80, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]
        indexes = [
            models.Index(
                fields=["thread"], condition=Q(status="queued"), name="messengerreply_queued"
            )
        ]

    def __str__(self):
        return f"reply {self.pk}: {self.status}"
