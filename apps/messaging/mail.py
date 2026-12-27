"""Django's own mail: password reset, error mail and notes to the owner.

EMAIL_BACKEND names this backend, so nothing sent through django.core.mail can skip the test list
(platform.md section 4). Alerts and campaigns do not come this way: the send gate and the providers
carry them (tasks B11 and B15).
"""

import copy
import logging
from email.utils import getaddresses

from anymail.exceptions import AnymailError
from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.base import BaseEmailBackend
from django.views.decorators.debug import sensitive_variables

from apps.core import normalize, secrets
from apps.core.models import Channel, Secret, SiteSettings, TestAddress

logger = logging.getLogger(__name__)

POSTMARK = "anymail.backends.postmark.EmailBackend"


class MailNotSent(Exception):
    """Postmark did not get or did not take the mail. The text names no address and no key."""


def _on_the_list(recipients):
    """Those of `recipients` that are on the test list, written as the list holds them."""
    kept = []
    for _name, typed in getaddresses(list(recipients)):
        address = normalize.email(typed)
        if address and TestAddress.has(Channel.EMAIL, address):
            kept.append(address)
    return kept


def _for_the_test_list(message):
    """`message` with only its listed recipients, or None when it has none.

    It is built again from the plain fields: nothing else on the old one can add a recipient
    (anymail's esp_extra could).
    """
    to, cc, bcc = (_on_the_list(getattr(message, field)) for field in ("to", "cc", "bcc"))
    if not (to or cc or bcc):
        return None
    listed = EmailMultiAlternatives(
        message.subject,
        message.body,
        message.from_email,
        to,
        cc=cc,
        bcc=bcc,
        reply_to=message.reply_to,
        attachments=message.attachments,
    )
    listed.content_subtype = message.content_subtype
    listed.alternatives = getattr(message, "alternatives", [])
    return listed


def _from_our_address(message, address):
    """Django's made-up senders give way to the address in Settings, which Postmark knows."""
    if not address or message.from_email not in (
        settings.DEFAULT_FROM_EMAIL,
        settings.SERVER_EMAIL,
    ):
        return message
    message = copy.copy(message)
    message.from_email = address
    return message


class GuardedEmailBackend(BaseEmailBackend):
    """The test list first, then Postmark. With the fake provider nothing leaves at all."""

    @sensitive_variables()
    def send_messages(self, email_messages):
        try:
            return self._deliver(email_messages)
        except Exception as error:
            if not self.fail_silently:
                raise
            # A warning, not an error: error mail comes this way and must not report itself.
            logger.warning("mail not sent: %s", type(error).__name__)
            return 0

    @sensitive_variables()
    def _deliver(self, email_messages):
        # Read only: an unsaved row has the defaults, test mode on.
        row = SiteSettings.objects.filter(pk=1).first() or SiteSettings()
        messages = list(email_messages)
        if row.test_mode or settings.FORCE_TEST_MODE:
            listed = [_for_the_test_list(message) for message in messages]
            messages = [message for message in listed if message is not None]
            if dropped := listed.count(None):
                logger.info("mail: %d not sent, nobody on the test list", dropped)
        if not messages:
            return 0
        if settings.PROVIDER_EMAIL != "live":
            logger.info("mail: %d not sent, the email provider is fake", len(messages))
            return 0
        token = secrets.get(Secret.Name.POSTMARK_SERVER_TOKEN)
        if not token:
            raise MailNotSent("no Postmark server token is saved under Connect your accounts")
        messages = [_from_our_address(message, row.email_from_alerts) for message in messages]
        try:
            return get_connection(POSTMARK, server_token=token, timeout=10).send_messages(messages)
        except AnymailError as error:
            # anymail's own text quotes the message and its addresses.
            raise MailNotSent(f"Postmark did not take it (HTTP {error.status_code})") from None
