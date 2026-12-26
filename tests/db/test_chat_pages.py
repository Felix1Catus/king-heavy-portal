"""B8 and B9: the public chat pages and the bot protection."""

import re
from datetime import timedelta
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from apps.chat import service, turnstile
from apps.chat.models import ChatSession
from apps.core.models import RateCounter, Secret, SiteSettings
from apps.core.secrets import encrypt
from apps.flows.models import CHAT, Flow
from apps.leads.models import Lead

# Without this, the transactional tests after the first lose the seeded rows.
pytestmark = pytest.mark.django_db(serialized_rollback=True)

ORIGIN = "http://testserver"


def day(days):
    return f"{timezone.localdate() + timedelta(days=days):%Y-%m-%d}T09:00"


class Page:
    """The chat as a browser uses it: reads the screen's hidden fields and button labels."""

    def __init__(self, client, query=""):
        self.client = client
        self.response = client.get(f"/chat/frame{query}")
        self.html = self.response.content.decode()

    def post(self, path, data, **headers):
        self.response = self.client.post(path, data, headers={"Origin": ORIGIN, **headers})
        self.html = self.response.content.decode()
        return self.response

    def hidden(self):
        return dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', self.html))

    def value(self, label):
        found = re.search(rf'value="([^"]*)"[^>]*>(?:\s*<span>)?{re.escape(label)}<', self.html)
        assert found, f"no {label!r} in: {self.html}"
        return found[1]

    def send(self, type_, expect=200, **fields):
        data = {**self.hidden(), "type": type_, **fields}
        path = "/chat/event" if "t" in data else "/chat/start"
        assert self.post(path, data).status_code == expect
        return self

    def press(self, label, **fields):
        return self.send(self.value(label), **fields)

    def answer(self, text):
        return self.send("answer", text=text)

    def to_phone(self):
        self.press("317G")
        self.press("Continue", chosen=[self.value("Rock grapple")])
        self.press("No, machine only")
        self.press("Delivery")
        self.answer("32256")
        self.answer(day(3))
        self.answer(day(5))
        return self.answer("Pat Example")

    @property
    def token(self):
        return self.hidden()["t"]


def test_the_frame_writes_nothing_and_sets_the_policy(client):
    site = SiteSettings.load()
    site.frame_ancestors = ["https://www.example.com/", "example.org", "bad; script-src *"]
    site.privacy_url = "https://www.example.com/privacy"
    site.office_phone = "+19045550100"
    site.save()
    page = Page(client, "?host=https://www.example.com&gclid=abc&utm_source=google")
    policy = page.response.headers["Content-Security-Policy"]
    assert policy.endswith("frame-ancestors 'self' https://www.example.com https://example.org")
    assert "script-src 'self' https://challenges.cloudflare.com;" in policy
    assert "X-Frame-Options" not in page.response.headers
    assert page.response.headers["Cache-Control"].count("no-store")
    assert 'data-host="https://www.example.com"' in page.html
    assert "This chat is saved" in page.html
    assert "https://www.example.com/privacy" in page.html
    assert 'href="tel:+19045550100"' in page.html
    assert page.hidden()["gclid"] == "abc"
    assert "challenges.cloudflare.com/turnstile" not in page.html  # no key, no widget
    assert not ChatSession.objects.exists()
    assert "data-host" not in Page(client, "?host=https://evil.test").html


def test_a_whole_chat_makes_one_lead_with_its_advert(client):
    page = Page(
        client,
        "?page=https://www.example.com/rent&utm_source=google&utm_medium=cpc&gclid=G1&gbraid=B1",
    )
    page.to_phone().answer("(904) 555-0142")
    page.answer("pat@example.com")
    page.send("skip")
    page.send("agree")
    page.send("confirm")
    assert "Start a new request" in page.html
    lead = Lead.objects.get()
    assert (lead.phone, lead.email, lead.complete) == ("+19045550142", "pat@example.com", True)
    assert lead.page_url == "https://www.example.com/rent"
    assert lead.tracking == {
        "utm_source": "google",
        "utm_medium": "cpc",
        "gclid": "G1",
        "gbraid": "B1",
    }
    session = ChatSession.objects.get()
    assert f'data-lead="{session.public_id}"' in page.html
    assert not page.response.cookies
    assert not client.cookies


def test_no_response_sets_a_cookie(client):
    page = Page(client)
    assert not page.response.cookies
    page.press("317G")
    token = page.token
    assert not page.response.cookies
    for path, data in (("/chat/resume", {"t": token}), ("/chat/event", {"t": "nobody"})):
        response = page.post(path, {**data, "type": "back", "seq": 0})
        assert not response.cookies
        assert "no-store" in response.headers["Cache-Control"]


def test_reload_resumes(client):
    page = Page(client)
    page.press("317G")
    token = page.token
    page.post("/chat/resume", {"t": token})
    assert 'hx-swap-oob="innerHTML:#log"' in page.html
    assert "Sure thing" in page.html
    assert "317G" in page.html
    assert "Rock grapple" in page.html
    assert page.token == token
    assert token not in page.response.headers.get("Location", "")


def test_a_bad_value_stays_on_the_screen_with_a_message(client):
    page = Page(client).to_phone().answer("12345")
    assert "Enter a US phone number" in page.html
    assert 'value="12345"' in page.html
    assert 'aria-invalid="true"' in page.html
    assert not Lead.objects.exists()


def test_back_start_over_and_talk_to_a_person(client):
    page = Page(client)
    assert 'value="handover"' in page.html
    assert 'value="back"' not in page.html
    page.send("handover")  # the first event may be this one
    assert "best number to reach you" in page.html
    assert 'value="handover"' not in page.html
    page.send("back")
    page.press("317G")
    page.send("restart")
    assert "Sure thing" in page.html
    page.send("handover")
    page.answer("(904) 555-0142")
    assert Lead.objects.get().wants_person


@pytest.mark.parametrize("path", ["/chat/start", "/chat/resume", "/chat/event"])
def test_posts_from_elsewhere_or_too_big_are_refused(client, path):
    data = {"type": "handover", "seq": 0, "t": "x"}
    assert client.post(path, data).status_code == 403
    assert client.post(path, data, headers={"Origin": "https://evil.test"}).status_code == 403
    big = {**data, "text": "a" * 17000}
    assert client.post(path, big, headers={"Origin": ORIGIN}).status_code == 413
    assert client.get(path).status_code == 405
    assert not ChatSession.objects.exists()


def test_unknown_events_and_tokens(client):
    page = Page(client)
    assert page.post("/chat/start", {"type": "nonsense", "seq": 0}).status_code == 400
    assert page.post("/chat/start", {"type": "back", "seq": "x"}).status_code == 400
    page.post("/chat/event", {"t": "nobody", "type": "back", "seq": 0})
    assert "This chat timed out" in page.html
    assert "Start again" in page.html
    page.post("/chat/resume", {"t": "nobody"})
    assert "data-expired" in page.html
    assert not ChatSession.objects.exists()  # /chat/event never makes one


def test_the_honeypot_makes_nothing(client):
    page = Page(client)
    page.send(page.value("317G"), company_url="http://spam.test")
    assert page.response["HX-Retarget"] == "#notice"
    assert not ChatSession.objects.exists()


@pytest.mark.parametrize(
    ("setting", "most"), [("CHAT_STARTS_PER_10_MIN", 2), ("CHAT_STARTS_PER_DAY", 3)]
)
def test_starts_are_limited_by_address(client, settings, setting, most):
    settings.CHAT_STARTS_PER_10_MIN = settings.CHAT_STARTS_PER_DAY = 100
    setattr(settings, setting, most)
    for _ in range(most):
        Page(client).press("317G")
    page = Page(client).press("317G")
    assert page.response["HX-Retarget"] == "#notice"
    assert "wait a few minutes" in page.html
    assert ChatSession.objects.count() == most
    # A visitor cannot pick their own address.
    page = Page(client)
    data = {**page.hidden(), "type": page.value("317G")}
    page.post("/chat/start", data, **{"X-Forwarded-For": "198.51.100.9"})
    assert ChatSession.objects.count() == most


def test_events_are_limited_by_chat(client, settings):
    settings.CHAT_EVENTS_PER_MINUTE = 1
    page = Page(client).press("317G")
    page.send("back")
    screen = page.html
    page.send("back")
    assert page.response["HX-Retarget"] == "#notice"
    assert screen != page.html


def test_too_many_refused_answers_leave_the_phone(client, settings):
    settings.CHAT_FAILURES_PER_SESSION = 2
    page = Page(client).to_phone()
    page.answer("1").answer("2")
    data = page.hidden()
    page.post("/chat/event", {**data, "type": "answer", "text": "(904) 555-0142"})
    assert "Please call us" in page.html
    assert not Lead.objects.exists()


def test_one_number_is_taken_in_a_few_chats_only(client, settings):
    settings.CHAT_SESSIONS_PER_PHONE_DAY = 1
    Page(client).to_phone().answer("904-555-0142")
    page = Page(client).to_phone().answer("(904) 555 0142")
    assert "already have your request" in page.html
    assert Lead.objects.count() == 1


def test_purge_drops_old_counts():
    from apps.chat import limits

    old = timezone.now() - timedelta(days=3)
    limits.bump("chat.start.x.600", old)
    limits.bump("other", old)
    limits.bump("chat.start.x.600", timezone.now())
    limits.purge()
    assert RateCounter.objects.count() == 2


def turnstile_on(settings, secret="real-secret"):  # noqa: S107 (made up)
    settings.TURNSTILE_SITE_KEY = "site-key"
    Secret.objects.create(name=Secret.Name.TURNSTILE_SECRET, ciphertext=encrypt(secret))


def test_a_site_key_without_a_secret_skips_turnstile(client, settings):
    settings.TURNSTILE_SITE_KEY = "site-key"
    page = Page(client)
    assert "cf-turnstile" not in page.html
    page.press("317G")
    assert ChatSession.objects.get().human_checked_at is None


@pytest.mark.parametrize(
    ("answer", "passes"),
    [
        ({"success": True, "hostname": "portal.test", "action": "chat-start"}, True),
        ({"success": True, "hostname": "elsewhere.test", "action": "chat-start"}, False),
        ({"success": True, "hostname": "portal.test", "action": "other"}, False),
        ({"success": False}, False),
        (OSError("down"), False),
    ],
)
def test_turnstile(client, settings, answer, passes):
    turnstile_on(settings)
    settings.TURNSTILE_HOSTNAME = "portal.test"
    page = Page(client)
    assert 'data-sitekey="site-key"' in page.html
    side = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
    with mock.patch.object(turnstile, "_ask", **side) as ask:
        page.send(page.value("317G"), **{"cf-turnstile-response": "token"})
    assert ask.called
    assert ChatSession.objects.exists() == passes
    if passes:
        assert ChatSession.objects.get().human_checked_at
    else:
        assert "data-reset" in page.html


def test_a_dummy_secret_skips_the_host_check_and_no_answer_is_refused(client, settings):
    turnstile_on(settings, "1x0000000000000000000000000000000AA")
    settings.TURNSTILE_HOSTNAME = "portal.test"
    page = Page(client)
    with mock.patch.object(turnstile, "_ask", return_value={"success": True}) as ask:
        page.press("317G")
        assert not ask.called
        assert not ChatSession.objects.exists()
        page = Page(client)
        page.send(page.value("317G"), **{"cf-turnstile-response": "token"})
    assert ChatSession.objects.exists()


def test_health(client):
    response = client.get("/chat/health")
    assert (response.status_code, response.content) == (200, b"ok")
    Flow.objects.filter(key=CHAT).update(published=None)
    with mock.patch("django.utils.log.AdminEmailHandler.emit") as emit:
        assert client.get("/chat/health").status_code == 503
    assert not emit.called
    page = Page(client)
    assert "not available" in page.html
    assert "<form" not in page.html


def test_a_crash_mails_no_posted_value(client, settings):
    settings.ADMINS = [("", "admin@example.com")]
    settings.DEBUG = False
    client.raise_request_exception = False
    page = Page(client).press("317G")
    with mock.patch.object(service, "submit", side_effect=RuntimeError("boom")):
        response = page.post(
            "/chat/event", {**page.hidden(), "type": "answer", "text": "Secretname Person"}
        )
    assert response.status_code == 500
    assert all("Secretname" not in message.body for message in mail.outbox)


def test_the_widget_and_the_test_page(client):
    widget = client.get("/chat/widget.js")
    assert widget.headers["Content-Type"].startswith("text/javascript")
    assert widget.headers["Cache-Control"] == "public, max-age=300"
    assert b"khe-chat:lead" in widget.content
    page = client.get("/chat/test").content.decode()
    assert reverse("chat:widget") in page
    assert 'id="khe-call"' in page


def test_padding_a_number_does_not_slip_past_the_limit(client, settings):
    settings.CHAT_SESSIONS_PER_PHONE_DAY = 1
    Page(client).to_phone().answer("904-555-0142")
    page = Page(client).to_phone().answer(" " * 80 + "904-555-0142\x01")
    assert "already have your request" in page.html
    assert Lead.objects.count() == 1


def test_a_chat_that_has_run_very_long_offers_the_phone_only(client, settings):
    settings.CHAT_LINES_PER_SESSION = 3
    page = Page(client).press("317G")
    page.send("back")
    assert "Please call us" in page.html
