import os
from pathlib import Path

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from tests.conftest import enrol


def pytest_collection_modifyitems(items):
    """Every browser test starts with the rows the migrations seed, whatever ran before it."""
    here = Path(__file__).parent
    for item in items:
        if item.path.parent == here:
            item.add_marker(pytest.mark.django_db(transaction=True, serialized_rollback=True))


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, browser_name):
    """PW_CHROMIUM_PATH names a Chromium to use instead of Playwright's own download."""
    path = os.environ.get("PW_CHROMIUM_PATH")
    if path and browser_name == "chromium":
        return {**browser_type_launch_args, "executable_path": path}
    return browser_type_launch_args


WATCH = """
window.violations = [];
document.addEventListener('securitypolicyviolation',
  (e) => window.violations.push(`${e.effectiveDirective} ${e.blockedURI}`));
"""


@pytest.fixture
def errors(page):
    """Page errors and console errors; violations are recorded in the page by WATCH."""
    found = []

    def console(message):
        # Django's own admin script listens for "unload", which new Chromium refuses and logs.
        # Not a CSP matter, and not our code.
        if message.type == "error" and "unload is not allowed" not in message.text:
            found.append(message.text)

    page.on("pageerror", lambda error: found.append(str(error)))
    page.on("console", console)
    page.add_init_script(WATCH)
    # The pages link no icon; the browser's own guess would log a 404 that is not ours to test.
    page.route("**/favicon.ico", lambda route: route.fulfill(status=204))
    return found


@pytest.fixture
def owner_page(page, live_server):
    """A browser signed in as the owner. Returns (open(path), clean())."""
    cache.clear()
    owner = User.objects.create_superuser("owner@example.com", "a-long-test-password")
    enrol(owner)
    client = Client()
    client.force_login(owner)
    session = client.cookies["sessionid"].value
    page.context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])

    def open_page(path):
        page.goto(f"{live_server.url}/admin/{path}")

    def clean():
        assert page.evaluate("window.violations") == []

    return open_page, clean
