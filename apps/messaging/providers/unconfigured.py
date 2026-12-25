"""A channel set to `live` that cannot send: it says so at once, never pretending."""

from .base import Outcome, SendResult


class Unconfigured:
    name = "none"

    def send(self, message):
        return SendResult(Outcome.REJECTED, provider=self.name, code="not_configured")
