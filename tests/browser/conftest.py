import os

import pytest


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
