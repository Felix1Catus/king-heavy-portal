"""SMS and email providers. Imported only by send, webhooks and reconcile (import-linter)."""

from django.conf import settings

from .fake import FakeProvider
from .postmark import PostmarkEmail
from .twilio import TwilioSms


def get(channel):
    """The provider of this channel."""
    mode = settings.PROVIDER_SMS if channel == "sms" else settings.PROVIDER_EMAIL
    if mode == "fake":
        return FakeProvider()
    return PostmarkEmail() if channel == "email" else TwilioSms()
