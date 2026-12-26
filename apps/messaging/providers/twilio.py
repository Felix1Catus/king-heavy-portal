"""Texts through Twilio (backend.md section 9). The send gate has already decided the message may
go. Nothing here logs a number, a message or a key, and twilio's own request log is off (settings).
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.utils import timezone
from twilio.base.exceptions import TwilioRestException
from twilio.http.http_client import TwilioHttpClient
from twilio.rest import Client

from apps.core import secrets
from apps.core.models import Secret, SiteSettings
from apps.messaging.handlers import InboundEvent, StatusEvent, twilio_status

from .base import Outcome, SendResult

TIMEOUT = 10
MARKETING_KEYS = ("sms_confirm", "sms_signed_up")


def client():
    """The Twilio client, or None while its three keys are not all saved. Tests stand in here."""
    sid = secrets.get(Secret.Name.TWILIO_ACCOUNT_SID)
    key = secrets.get(Secret.Name.TWILIO_API_KEY_SID)
    secret = secrets.get(Secret.Name.TWILIO_API_KEY_SECRET)
    if not (sid and key and secret):
        return None
    return Client(key, secret, sid, http_client=TwilioHttpClient(timeout=TIMEOUT))


def _service(message, site):
    """Which Messaging Service: offers, their confirmation and an answer on that number go
    through the marketing one; everything else through the alerts one."""
    marketing = (
        message.category == "marketing"
        or message.system_key in MARKETING_KEYS
        or (message.from_address and message.from_address == site.sms_from_marketing)
    )
    return site.twilio_service_marketing if marketing else site.twilio_service_alerts


def _seconds_left(site):
    """Until marketing hours end today, so that Twilio does not deliver a queued offer later."""
    now = timezone.now().astimezone(ZoneInfo(site.business_tz))
    end = now.replace(
        hour=site.marketing_end.hour, minute=site.marketing_end.minute, second=0, microsecond=0
    )
    return max(1, min(36000, int((end - now).total_seconds())))


class TwilioSms:
    name = "twilio"

    def send(self, message):
        site = SiteSettings.load()
        service = _service(message, site)
        api = client()
        if not (api and service):
            return self._result(Outcome.REJECTED, code="not_configured")
        options = {}
        if message.category == "marketing":
            options["validity_period"] = _seconds_left(site)
        try:
            sent = api.messages.create(
                to=message.to_address,
                body=message.body,
                messaging_service_sid=service,
                status_callback=f"{settings.PUBLIC_BASE_URL}/hooks/twilio/status/?m={message.pk}",
                smart_encoded=True,
                **options,
            )
        except TwilioRestException as error:
            if error.status == 429:
                return self._result(Outcome.NOT_SENT, code="429")
            if 400 <= error.status < 500:
                return self._result(Outcome.REJECTED, code=str(error.code or error.status))
            return self._result(Outcome.UNKNOWN, code=str(error.status))
        except requests.ConnectTimeout:  # never reached Twilio
            return self._result(Outcome.NOT_SENT, code="no_connection")
        except (requests.RequestException, OSError):
            return self._result(Outcome.UNKNOWN, code="timeout")
        return self._result(Outcome.ACCEPTED, provider_id=sent.sid)

    def fetch_since(self, since):
        """What Twilio has on record since `since`, oldest first: replies, and how ours went."""
        api = client()
        if api is None:
            return None
        found = []
        # Twilio filters by date only, so older ones are dropped here.
        day = datetime(since.year, since.month, since.day, tzinfo=UTC) - timedelta(days=1)
        for row in api.messages.list(date_sent_after=day):
            sent = row.date_sent or row.date_created
            if sent is None or sent < since:
                continue
            if row.direction == "inbound":
                found.append(
                    (
                        sent,
                        InboundEvent(
                            self.name,
                            row.sid,
                            "sms",
                            row.from_,
                            row.to or "",
                            body=row.body or "",
                            received_at=sent,
                        ),
                    )
                )
            elif status := twilio_status(row.status):
                code = str(row.error_code or "")
                found.append((sent, StatusEvent(self.name, row.sid, None, status, code)))
        return [event for _, event in sorted(found, key=lambda pair: pair[0])]

    def _result(self, outcome, **fields):
        return SendResult(outcome, provider=self.name, **fields)
