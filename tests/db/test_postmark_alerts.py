"""Alert email through the Postmark provider. Postmark itself is never called."""

import json
from types import SimpleNamespace

import pytest
import requests
from anymail.exceptions import AnymailRequestsAPIError
from django.core.mail import EmailMessage

from apps.core import secrets
from apps.core.models import Secret, SiteSettings
from apps.messaging import providers
from apps.messaging.providers import postmark
from apps.messaging.providers.base import Outcome

pytestmark = pytest.mark.django_db


def mail(category="staff"):
    return SimpleNamespace(
        pk=1,
        category=category,
        subject="New lead",
        body="Call them.",
        to_address="team@example.com",
    )


@pytest.fixture
def ready(settings, monkeypatch):
    """Live email with a made-up key, sent into Django's test outbox."""
    settings.PROVIDER_EMAIL = "live"
    SiteSettings.load()
    SiteSettings.objects.filter(pk=1).update(email_from_alerts="alerts@example.com")
    token = secrets.encrypt("made-up-token")
    Secret.objects.create(name=Secret.Name.POSTMARK_SERVER_TOKEN, ciphertext=token)
    asked = []

    def connection(backend, **options):
        asked.append((backend, options["server_token"]))
        from django.core.mail.backends.locmem import EmailBackend

        return EmailBackend()

    monkeypatch.setattr(postmark, "get_connection", connection)
    return asked


def test_live_email_goes_through_postmark(ready, mailoutbox):
    result = providers.get("email").send(mail())
    assert result.outcome == Outcome.ACCEPTED
    assert ready == [(postmark.BACKEND, "made-up-token")]
    assert [(m.from_email, m.to, m.subject) for m in mailoutbox] == [
        ("alerts@example.com", ["team@example.com"], "New lead")
    ]


@pytest.mark.parametrize("category", ["marketing"])
def test_only_our_own_messages_go(category, ready, mailoutbox):
    assert providers.get("email").send(mail(category)).code == "not_configured"
    assert mailoutbox == []


def test_no_sender_address_sends_nothing(ready, mailoutbox):
    SiteSettings.objects.filter(pk=1).update(email_from_alerts="")
    assert providers.get("email").send(mail()).code == "not_configured"
    assert mailoutbox == []


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (422, Outcome.REJECTED),
        (429, Outcome.NOT_SENT),
        (503, Outcome.NOT_SENT),
        (None, Outcome.UNKNOWN),
    ],
)
def test_what_postmark_answers(status, outcome, ready, monkeypatch):
    def fail(self, fail_silently=False):
        raise AnymailRequestsAPIError("no", status_code=status)

    monkeypatch.setattr(EmailMessage, "send", fail)
    assert providers.get("email").send(mail()).outcome == outcome


@pytest.mark.parametrize(
    ("status", "answer", "outcome"),
    [
        (200, {"ErrorCode": 0, "Message": "OK", "MessageID": "m-1"}, Outcome.ACCEPTED),
        (422, {"ErrorCode": 406, "Message": "Found inactive addresses: team@example.com. "
               "Inactive recipients have bounced."}, Outcome.REJECTED),
    ],
)  # fmt: skip
def test_the_real_backend_with_postmark_itself_stubbed(
    status, answer, outcome, settings, monkeypatch
):
    settings.PROVIDER_EMAIL = "live"
    SiteSettings.load()
    SiteSettings.objects.filter(pk=1).update(email_from_alerts="alerts@example.com")
    token = secrets.encrypt("made-up-token")
    Secret.objects.create(name=Secret.Name.POSTMARK_SERVER_TOKEN, ciphertext=token)
    asked = []

    def postmark_answers(session, method, url, **kwargs):
        asked.append((url, kwargs["headers"]["X-Postmark-Server-Token"]))
        response = requests.Response()
        response.status_code, response.url = status, url
        response._content = json.dumps({**answer, "To": "team@example.com"}).encode()
        return response

    monkeypatch.setattr(requests.Session, "request", postmark_answers)
    assert providers.get("email").send(mail()).outcome == outcome
    assert asked == [("https://api.postmarkapp.com/email", "made-up-token")]
