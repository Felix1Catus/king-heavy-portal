"""Email through Postmark: team alerts, replies to chat visitors, offers confirmations and offers
(tasks B15, D7). Offers go on the broadcast stream, with Postmark's unsubscribe link.

The gate in send.py has already decided the message may go. Delivery and bounce reports arrive at
the webhooks. Nothing here logs an address or the key.
"""

import requests
from anymail.exceptions import AnymailError, AnymailRecipientsRefused
from anymail.message import AnymailMessage
from django.core.mail import get_connection

from apps.core import secrets
from apps.core.models import Secret, SiteSettings
from apps.messaging import reply_address

from .base import Outcome, SendResult

BACKEND = "anymail.backends.postmark.EmailBackend"
SUPPRESSIONS = "https://api.postmarkapp.com/message-streams/{}/suppressions/dump"
DELETE = "https://api.postmarkapp.com/message-streams/{}/suppressions/delete"
STREAMS = ("outbound", "broadcast")
UNSUBSCRIBE = "{{{ pm:unsubscribe }}}"  # Postmark puts the person's own link here
CUSTOMERS = ("marketing", "visitor", "confirmation")  # whose answers come back to the portal


class PostmarkEmail:
    name = "postmark"

    def send(self, message):
        offer = message.category == "marketing"
        if message.category not in ("staff", "test", *CUSTOMERS):
            return self._result(Outcome.REJECTED, code="not_configured")
        token = secrets.get(Secret.Name.POSTMARK_SERVER_TOKEN)
        site = SiteSettings.load()
        sender = site.email_from_alerts
        if message.category == "confirmation":
            sender = site.email_from_marketing or sender
        if offer:  # never from the alerts sender: complaints about offers must not stop alerts
            sender = site.email_from_marketing
        if not (token and sender):
            return self._result(Outcome.REJECTED, code="not_configured")
        mail = AnymailMessage(
            message.subject,
            f"{message.body}\n\nUnsubscribe: {UNSUBSCRIBE}" if offer else message.body,
            sender,
            [message.to_address],
            connection=get_connection(BACKEND, server_token=token, timeout=10),
        )
        mail.metadata = {"message_id": str(message.pk)}  # comes back with each report
        mail.tags = [message.category]
        mail.track_opens = False
        mail.esp_extra = {"MessageStream": "broadcast" if offer else "outbound"}
        if message.category in CUSTOMERS:
            if back := reply_address.make(message.pk, site.email_reply_domain):
                mail.reply_to = [back]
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

    def suppressions(self):
        """(stream, address, reason, when) of everybody Postmark refuses to write to, or None
        while there is no key."""
        token = secrets.get(Secret.Name.POSTMARK_SERVER_TOKEN)
        if not token:
            return None
        found = []
        for stream in STREAMS:
            answer = requests.get(
                SUPPRESSIONS.format(stream),
                headers={"Accept": "application/json", "X-Postmark-Server-Token": token},
                timeout=30,
            )
            if answer.status_code == 404 or answer.status_code == 422:
                continue  # this server has no such stream
            answer.raise_for_status()
            for row in answer.json().get("Suppressions", []):
                found.append(
                    (
                        stream,
                        row.get("EmailAddress", ""),
                        row.get("SuppressionReason", ""),
                        row.get("CreatedAt", ""),
                    )
                )
        return found

    def unsuppress(self, address, streams):
        """Let Postmark write to an address again; without this it goes on refusing."""
        token = secrets.get(Secret.Name.POSTMARK_SERVER_TOKEN)
        if not token:
            return
        for stream in streams:
            answer = requests.post(
                DELETE.format(stream),
                json={"Suppressions": [{"EmailAddress": address}]},
                headers={"Accept": "application/json", "X-Postmark-Server-Token": token},
                timeout=30,
            )
            if answer.status_code not in (404, 422):  # this server has no such stream
                answer.raise_for_status()

    def _result(self, outcome, **fields):
        return SendResult(outcome, provider=self.name, **fields)
