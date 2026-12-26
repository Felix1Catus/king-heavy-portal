"""What a provider answers (backend.md section 9). `send` never raises."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"  # refused: trying again will not help
    NOT_SENT = "not_sent"  # it surely did not go: try again
    UNKNOWN = "unknown"  # it may have gone


@dataclass(frozen=True)
class SendResult:
    outcome: Outcome
    provider: str = ""
    provider_id: str = ""
    code: str = ""
    events: tuple = ()  # status reports to apply at once; only the fake gives any


class Provider(Protocol):
    name: str

    def send(self, message) -> SendResult: ...
