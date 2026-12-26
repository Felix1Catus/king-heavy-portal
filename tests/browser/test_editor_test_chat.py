"""C7: the test chat's page in a real browser: htmx, the CSRF token and the strict policy."""

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.chat.models import ChatSession
from apps.flows.models import Flow

pytestmark = pytest.mark.browser


def test_the_test_chat_runs_in_a_frame_without_a_violation(page, live_server, errors):
    cache.clear()
    user = User.objects.create_superuser("owner@example.com", "a-long-test-password")
    user.skipped_authenticator_at = timezone.now()
    user.save()
    client = Client()
    client.force_login(user)
    session = client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    flow = Flow.objects.get(key="chat")
    start = next(s for s in flow.draft["steps"] if s["id"] == flow.draft["start"])

    # The editor page stands in as the parent: it frames the test chat and hears where it is.
    page.goto(f"{live_server.url}/portal/flows/{flow.pk}/edit")
    page.evaluate(
        """(src) => {
            window.heard = [];
            addEventListener('message', (e) => window.heard.push(e.data));
            const frame = document.createElement('iframe');
            frame.name = 'test';
            frame.src = src;
            document.body.append(frame);
        }""",
        f"/portal/flows/{flow.pk}/test",
    )
    chat = page.frame_locator("iframe[name=test]")
    chat.get_by_role("button", name=start["buttons"][0]["label"], exact=True).click()
    expect(chat.locator(".visitor")).to_have_text(start["buttons"][0]["label"])
    chat.get_by_role("button", name="Talk to a person").click()
    expect(chat.locator("#answer")).to_be_visible()
    steps = page.evaluate("window.heard.filter(m => m.type === 'khe:test').map(m => m.step)")
    assert steps[0] == start["id"]
    assert len(set(steps)) > 1
    assert page.evaluate("window.violations") == []
    assert page.frame(name="test").evaluate("window.violations") == []
    assert errors == []
    assert not ChatSession.objects.exists()
