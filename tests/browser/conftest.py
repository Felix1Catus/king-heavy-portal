import os

import pytest


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, browser_name):
    """PW_CHROMIUM_PATH names a Chromium to use instead of Playwright's own download."""
    path = os.environ.get("PW_CHROMIUM_PATH")
    if path and browser_name == "chromium":
        return {**browser_type_launch_args, "executable_path": path}
    return browser_type_launch_args
