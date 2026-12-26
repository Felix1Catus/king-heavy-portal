"""Email through Postmark: team alerts and replies to chat visitors (part of task B15).

The gate in send.py has already decided the message may go. Bounce and delivery reports need the
webhooks of B15, so a message ends at "sent". Nothing here logs an address or the key.
"""

from anymail.exceptions import AnymailError, AnymailRecipientsRefused
from django.core.mail import EmailMessage, get_connection

from apps.core import secrets
from apps.core.models import Secret, SiteSettings

from .base import Outcome, SendResult

BACKEND = "anymail.backends.postmark.EmailBackend"


class PostmarkEmail:
    name = "postmark"

    def send(self, message):
        # Marketing needs its own stream and unsubscribe handling, which are not built.
        if message.category not in ("staff", "test", "visitor"):
            return self._result(Outcome.REJECTED, code="not_configured")
        token = secrets.get(Secret.Name.POSTMARK_SERVER_TOKEN)
        sender = SiteSettings.load().email_from_alerts
        if not (token and sender):
            return self._result(Outcome.REJECTED, code="not_configured")
        mail = EmailMessage(
            message.subject,
            message.body,
            sender,
            [message.to_address],
            connection=get_connection(BACKEND, server_token=token, timeout=10),
        )
        try:
            mail.send()
        except AnymailRecipientsRefused:  # a bad or inactive address
            return self._result(Outcome.REJECTED, code="bad_address")
        except AnymailError as error:
            status = error.status_code
            if status == 429 or (status or 0) >= 500:
                return self._result(Outcome.NOT_SENT, code=str(status))
            if status:  # Postmark answered and said no
                return self._result(Outcome.REJECTED, code=f"postmark_{status}")
            return self._result(Outcome.UNKNOWN, code="timeout")
        except OSError:  # no connection, or no answer in time
            return self._result(Outcome.UNKNOWN, code="timeout")
        sent = getattr(mail, "anymail_status", None)
        return self._result(
            Outcome.ACCEPTED, provider_id=str(getattr(sent, "message_id", "") or "")
        )

    def _result(self, outcome, **fields):
        return SendResult(outcome, provider=self.name, **fields)
