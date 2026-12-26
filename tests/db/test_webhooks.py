"""The Twilio adapter and webhooks, the Postmark webhooks and reconciliation (B14, B15, B17).
Twilio and Postmark are never called: a stub client stands in.
"""

import base64
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import requests
from django.conf import settings as django_settings
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from procrastinate.contrib.django.models import ProcrastinateJob
from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator

from apps.consent.models import Suppression
from apps.core import secrets
from apps.core.models import Heartbeat, Secret, SiteSettings
from apps.messaging import events, providers, reconcile, send
from apps.messaging.models import InboundMessage, Message, ProviderEvent
from apps.messaging.providers import twilio
from apps.messaging.providers.base import Outcome

PHONE = "+19045550114"
TOKEN = "made-up-auth-token"
ACCOUNT = "ACmadeup"


def save(name, value):
    Secret.objects.create(name=name, ciphertext=secrets.encrypt(value))


@pytest.fixture
def keys(db):
    save(Secret.Name.TWILIO_ACCOUNT_SID, ACCOUNT)
    save(Secret.Name.TWILIO_AUTH_TOKEN, TOKEN)
    SiteSettings.load()
    SiteSettings.objects.update(
        test_mode=False, twilio_service_alerts="MG-a", twilio_service_marketing="MG-m"
    )


class Stub:
    """Stands where twilio.rest.Client does."""

    def __init__(self, raises=None, rows=()):
        self.raises, self.rows, self.asked = raises, list(rows), []
        self.messages = self

    def create(self, **options):
        self.asked.append(options)
        if self.raises:
            raise self.raises
        return SimpleNamespace(sid=f"SM{len(self.asked)}")

    def list(self, date_sent_after):
        return self.rows


@pytest.fixture
def stub(keys, monkeypatch, settings):
    settings.PROVIDER_SMS = "live"
    made = Stub()
    monkeypatch.setattr(twilio, "client", lambda: made)
    return made


def text(category="staff", system_key="", **fields):
    return Message(
        pk=7,
        channel="sms",
        category=category,
        to_address=PHONE,
        body="Hi",
        system_key=system_key,
        **fields,
    )


@pytest.mark.parametrize(
    ("category", "system_key", "service"),
    [
        ("staff", "", "MG-a"),
        ("visitor", "", "MG-a"),
        ("marketing", "", "MG-m"),
        ("confirmation", "sms_confirm", "MG-m"),
        ("confirmation", "stop_ack", "MG-a"),
    ],
)
def test_what_twilio_is_asked(category, system_key, service, stub):
    result = providers.get("sms").send(text(category, system_key))
    assert (result.outcome, result.provider_id) == (Outcome.ACCEPTED, "SM1")
    (asked,) = stub.asked
    assert asked["messaging_service_sid"] == service
    assert asked["status_callback"] == f"{django_settings.PUBLIC_BASE_URL}/hooks/twilio/status/?m=7"
    assert ("validity_period" in asked) == (category == "marketing")


@pytest.mark.parametrize(
    ("error", "outcome", "code"),
    [
        (TwilioRestException(400, "/", code=21610), Outcome.REJECTED, "21610"),
        (TwilioRestException(429, "/"), Outcome.NOT_SENT, "429"),
        (TwilioRestException(503, "/"), Outcome.UNKNOWN, "503"),
        (requests.ConnectTimeout(), Outcome.NOT_SENT, "no_connection"),
        (requests.ReadTimeout(), Outcome.UNKNOWN, "timeout"),
        (requests.ConnectionError(), Outcome.UNKNOWN, "timeout"),
    ],
)
def test_what_twilio_answers(error, outcome, code, stub):
    stub.raises = error
    result = providers.get("sms").send(text())
    assert (result.outcome, result.code) == (outcome, code)


def test_without_keys_nothing_is_sent(keys, settings):
    settings.PROVIDER_SMS = "live"
    assert providers.get("sms").send(text()).code == "not_configured"


def post(client, path, data, *, token=TOKEN, signature=None):
    url = django_settings.PUBLIC_BASE_URL + path
    signature = signature or RequestValidator(token).compute_signature(url, data)
    return client.post(path, data, HTTP_X_TWILIO_SIGNATURE=signature)


def inbound_post(**more):
    return {
        "AccountSid": ACCOUNT,
        "MessageSid": "SM-in-1",
        "From": PHONE,
        "To": "+19045550190",
        "Body": "STOP",
        **more,
    }


def test_an_inbound_text_is_taken_once(client, keys):
    for _ in range(2):
        response = post(client, "/hooks/twilio/inbound/", inbound_post())
        assert (response.status_code, response["Content-Type"]) == (200, "text/xml")
    assert InboundMessage.objects.count() == 1
    assert ProviderEvent.objects.get().processed_at
    assert Suppression.objects.get().reason == "sms_stop"


@pytest.mark.parametrize(
    "wrong",
    [{"signature": "nonsense"}, {"token": "another-token"}],
)
def test_a_bad_signature_is_refused(wrong, client, keys):
    assert post(client, "/hooks/twilio/inbound/", inbound_post(), **wrong).status_code == 403
    assert not InboundMessage.objects.exists()


def test_another_accounts_post_and_no_key_are_refused(client, keys):
    data = inbound_post(AccountSid="ACother")
    assert post(client, "/hooks/twilio/inbound/", data).status_code == 403
    Secret.objects.all().delete()
    assert post(client, "/hooks/twilio/inbound/", inbound_post()).status_code == 403


def test_status_reports_move_a_message_forward_only(client, keys):
    message = Message.objects.create(
        channel="sms",
        category="marketing",
        to_address=PHONE,
        idempotency_key="s",
        status="unknown",
    )
    path = f"/hooks/twilio/status/?m={message.pk}"
    base = {"AccountSid": ACCOUNT, "MessageSid": "SM9", "To": PHONE}
    assert post(client, path, {**base, "MessageStatus": "delivered"}).status_code == 200
    post(client, path, {**base, "MessageStatus": "sent"})  # late
    message.refresh_from_db()
    assert (message.status, message.provider_id) == ("delivered", "SM9")


def test_error_21610_opts_the_number_out(client, keys):
    data = {
        "AccountSid": ACCOUNT,
        "MessageSid": "SM8",
        "To": PHONE,
        "MessageStatus": "undelivered",
        "ErrorCode": "21610",
    }
    post(client, "/hooks/twilio/status/", data)
    assert Suppression.objects.get().reason == "sms_21610"


def test_a_report_that_failed_is_done_again(client, keys, monkeypatch):
    from apps.messaging import inbound

    real = inbound.on_inbound
    monkeypatch.setattr(inbound, "on_inbound", lambda event: 1 / 0)
    assert post(client, "/hooks/twilio/inbound/", inbound_post()).status_code == 200
    assert ProviderEvent.objects.get().processed_at is None
    monkeypatch.setattr(inbound, "on_inbound", real)
    ProviderEvent.objects.update(received_at=timezone.now() - timedelta(minutes=5))
    reconcile.redo_events()
    assert ProviderEvent.objects.get().processed_at
    assert Suppression.objects.exists()
    events.process(ProviderEvent.objects.get().pk)  # again: nothing changes
    assert InboundMessage.objects.count() == 1


# Postmark


def test_what_postmark_is_asked_for_a_confirmation(db, settings, monkeypatch):
    """The real anymail backend builds the request; only the HTTP call is replaced."""
    settings.PROVIDER_EMAIL = "live"
    save(Secret.Name.POSTMARK_SERVER_TOKEN, "made-up-token")
    SiteSettings.load()
    SiteSettings.objects.update(email_from_alerts="alerts@example.com")
    asked = []

    def request(self, method, url, **options):
        asked.append(json.loads(options["data"]))
        answer = requests.Response()
        answer.status_code = 200
        answer._content = json.dumps(
            {"ErrorCode": 0, "Message": "OK", "MessageID": "pm-9", "To": "dee@example.com"}
        ).encode()
        return answer

    monkeypatch.setattr(requests.Session, "request", request)
    message = Message(
        pk=5,
        channel="email",
        category="confirmation",
        to_address="dee@example.com",
        subject="s",
        body="b",
    )
    result = providers.get("email").send(message)
    assert (result.outcome, result.provider_id, result.code) == (Outcome.ACCEPTED, "pm-9", "")
    (body,) = asked
    assert (body["MessageStream"], body["Metadata"], body["Tag"]) == (
        "outbound",
        {"message_id": "5"},
        "confirmation",
    )


def test_the_real_twilio_client_is_built_from_the_saved_keys(keys):
    assert twilio.client() is None
    save(Secret.Name.TWILIO_API_KEY_SID, "SKmadeup")
    save(Secret.Name.TWILIO_API_KEY_SECRET, "made-up")
    assert twilio.client().account_sid == ACCOUNT


SECRET = "hook:made-up-secret"


def postmark(client, path, data, secret=SECRET):
    header = "Basic " + base64.b64encode(secret.encode()).decode()
    return client.post(
        path, json.dumps(data), content_type="application/json", HTTP_AUTHORIZATION=header
    )


@pytest.fixture
def hooks(settings, db):
    settings.ANYMAIL = {"WEBHOOK_SECRET": SECRET}
    SiteSettings.load()


def email(**fields):
    return Message.objects.create(
        channel="email",
        category="marketing",
        to_address="dee@example.com",
        idempotency_key="e",
        status="sent",
        **fields,
    )


def report(kind, message, **more):
    return {
        "RecordType": kind,
        "MessageID": "pm-1",
        "Metadata": {"message_id": str(message.pk)},
        "Recipient": message.to_address,
        "Email": message.to_address,
        **more,
    }


@pytest.mark.parametrize(
    ("kind", "more", "status", "stops"),
    [
        ("Delivery", {}, "delivered", []),
        ("Bounce", {"Type": "HardBounce"}, "bounced", [("hard_bounce", "all")]),
        ("Bounce", {"Type": "SoftBounce"}, "sent", []),
        ("Bounce", {"Type": "Transient"}, "sent", []),
        ("SpamComplaint", {}, "sent", [("complaint", "all")]),
        (
            "SubscriptionChange",
            {"SuppressSending": True, "SuppressionReason": "ManualSuppression"},
            "sent",
            [("email_unsubscribe", "marketing")],
        ),
        ("SubscriptionChange", {"SuppressSending": False}, "sent", []),
    ],
)
def test_postmark_reports(kind, more, status, stops, client, hooks):
    message = email()
    data = report(kind, message, **more)
    assert postmark(client, "/anymail/postmark/tracking/", data).status_code == 200
    message.refresh_from_db()
    assert message.status == status
    assert list(Suppression.objects.values_list("reason", "scope")) == stops


@pytest.mark.parametrize("path", ["tracking", "inbound"])
def test_no_secret_no_access(path, client, hooks, settings):
    address = f"/anymail/postmark/{path}/"
    assert postmark(client, address, {}, secret="hook:wrong").status_code == 403
    assert client.post(address, "{}", content_type="application/json").status_code == 403
    settings.ANYMAIL = {"WEBHOOK_SECRET": ""}
    assert postmark(client, address, {}, secret="").status_code == 403


def inbound_email(**more):
    return {
        "FromFull": {"Email": "dee@example.com", "Name": "Dee"},
        "ToFull": [{"Email": "office@example.com", "Name": ""}],
        "Subject": "Re: offers",
        "TextBody": "What does it cost for a week?",
        "MessageID": "pm-in-1",
        "Headers": [],
        "Attachments": [],
        **more,
    }


def test_an_inbound_email_is_stored(client, hooks):
    for _ in range(2):
        assert postmark(client, "/anymail/postmark/inbound/", inbound_email()).status_code == 200
    row = InboundMessage.objects.get()
    assert (row.channel, row.from_address, row.keyword) == ("email", "dee@example.com", "")
    assert row.body == "What does it cost for a week?"


def test_an_out_of_office_is_not_a_reply(client, hooks):
    data = inbound_email(Headers=[{"Name": "Auto-Submitted", "Value": "auto-replied"}])
    postmark(client, "/anymail/postmark/inbound/", data)
    assert InboundMessage.objects.get().keyword == "auto"
    assert not InboundMessage.objects.answers().exists()


# Reconciliation, sweep, restore


def row(sid, direction, ago, **fields):
    when = timezone.now() - ago
    values = {"status": "received", "error_code": None, "body": "", "from_": PHONE, "to": ""}
    return SimpleNamespace(
        sid=sid, direction=direction, date_sent=when, date_created=when, **{**values, **fields}
    )


def test_a_stop_sent_during_an_outage_is_found(stub):
    Heartbeat.objects.create(name="reconcile_twilio", at=timezone.now() - timedelta(hours=2))
    stub.rows = [
        row("SM-1", "inbound", timedelta(hours=1), body="STOP"),
        row("SM-0", "inbound", timedelta(days=2), body="older than the mark"),
    ]
    for _ in range(2):
        reconcile.texts_since_last_time()
    assert InboundMessage.objects.get().provider_id == "SM-1"
    assert Suppression.objects.get().reason == "sms_stop"
    assert Heartbeat.objects.get(name="reconcile_twilio").at > timezone.now() - timedelta(minutes=1)


def test_a_postmark_suppression_is_taken_over_unless_lifted_since(db, monkeypatch):
    from apps.messaging.providers.fake import FakeProvider

    listed = [("outbound", "Dee@Example.com", "HardBounce", "2026-01-01T00:00:00Z")]
    monkeypatch.setattr(FakeProvider, "suppressions", lambda self: listed)
    reconcile.email_suppressions()
    reconcile.email_suppressions()
    standing = Suppression.objects.get()
    assert (standing.address, standing.reason) == ("dee@example.com", "hard_bounce")
    Suppression.objects.update(lifted_at=timezone.now())
    reconcile.email_suppressions()
    assert not Suppression.objects.active().exists()


def jobs_for(message):
    return ProcrastinateJob.objects.filter(lock=f"message:{message.pk}", status="todo")


def test_the_sweep_gives_back_a_lost_job_and_nothing_else(clean_queue):
    lost = send.queue("email", "staff", "a@example.com", "lost", "x", subject="s")
    kept = send.queue("email", "staff", "a@example.com", "kept", "x", subject="s")
    gave_up = send.queue("email", "staff", "a@example.com", "gone", "x", subject="s")
    with connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM procrastinate_events WHERE job_id IN"
            " (SELECT id FROM procrastinate_jobs WHERE lock <> %s)",
            [f"message:{kept.pk}"],
        )
        cursor.execute("DELETE FROM procrastinate_jobs WHERE lock <> %s", [f"message:{kept.pk}"])
    Message.objects.update(created_at=timezone.now() - timedelta(hours=1))
    Message.objects.filter(pk=gave_up.pk).update(status="failed", reason="gave_up")
    reconcile.sweep()
    reconcile.sweep()
    assert [jobs_for(m).count() for m in (lost, kept, gave_up)] == [1, 1, 0]


def test_after_restore_pauses_and_drops_what_was_waiting(clean_queue):
    send.queue("email", "marketing", "b@example.com", "m", "x", subject="s")
    send.queue("email", "staff", "a@example.com", "s", "x", subject="s")
    going = send.queue("email", "visitor", "c@example.com", "v", "x", subject="s")
    Message.objects.filter(pk=going.pk).update(status="sending")
    call_command("after_restore")
    assert SiteSettings.load().sending_paused
    got = dict(Message.objects.values_list("idempotency_key", "status"))
    assert got == {"m": "blocked", "v": "unknown", "s": "queued"}
