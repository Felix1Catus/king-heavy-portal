"""The stand-in for Twilio and Postmark: nothing leaves. The address says how it behaves.

Texts, by the end of +1904555xxxx: 0102 refused, 0103 no answer, 0104 not sent the first time,
0105 not delivered, 0106 opted out at the carrier. Emails: bounce@, complain@, unknown@.
Every other address: delivered.
"""

import os
import time
import uuid

from django.conf import settings

from apps.messaging.handlers import InboundEvent, StatusEvent
from apps.messaging.models import FakeCall

from .base import Outcome, SendResult


class FakeProvider:
    name = "fake"

    def send(self, message):
        # On a real server a fake send must show as failed, so nobody believes an alert went.
        if not settings.FAKE_DELIVERS:
            return self._result(Outcome.REJECTED, code="fake_provider")
        hang = os.environ.get("FAKE_HANG")  # for the tests that kill a worker
        if hang == "before_accept":
            time.sleep(600)
        FakeCall.objects.create(
            message_id=message.pk,
            channel=message.channel,
            to=message.to_address,
            body=message.body,
        )
        if hang == "after_accept":
            time.sleep(600)
        return self._answer(message)

    def fetch_since(self, since):
        return None  # nothing to read back: the fake hands everything straight to the handlers

    def suppressions(self):
        return []

    def unsuppress(self, address, streams):
        pass

    def _answer(self, message):
        to = message.to_address
        is_sms = message.channel == "sms"
        ending = to[-4:] if is_sms and to.startswith("+1904555") else ""
        name = "" if is_sms else to.partition("@")[0]
        if ending == "0102":
            return self._result(Outcome.REJECTED, code="21211")
        if ending == "0106":
            return self._result(Outcome.REJECTED, code="21610")
        if ending == "0103" or name == "unknown":
            return self._result(Outcome.UNKNOWN, code="timeout")
        if ending == "0104" and message.attempts == 1:
            return self._result(Outcome.NOT_SENT, code="429")

        provider_id = f"fake-{message.pk}-{message.attempts}"
        status, code, opt_out = "delivered", "", ""
        if ending == "0105":
            status, code = "failed", "undelivered"
        elif name == "bounce":
            status, code, opt_out = "bounced", "hard_bounce", "hard_bounce"
        elif name == "complain":
            opt_out = "complaint"
        event = StatusEvent(self.name, provider_id, message.pk, status, code, opt_out)
        return self._result(Outcome.ACCEPTED, provider_id=provider_id, events=(event,))

    def _result(self, outcome, **fields):
        return SendResult(outcome, provider=self.name, **fields)


def reply(from_, body, to="", channel="sms", subject="", provider_id=""):
    """A customer answering, for tests and demos: straight to the same handler the webhooks use."""
    from apps.messaging import inbound  # it imports send, which imports the providers

    provider_id = provider_id or f"fake-in-{uuid.uuid4().hex}"
    return inbound.on_inbound(
        InboundEvent("fake", provider_id, channel, from_, to, subject=subject, body=body)
    )
