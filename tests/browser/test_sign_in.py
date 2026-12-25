"""A4: sign in and set up the second code in a real browser, under both CSP policies."""

import time

import pytest
from allauth.mfa.totp.internal.auth import format_hotp_value, hotp_value
from django.core.cache import cache
from django.db import connection
from playwright.sync_api import expect
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.accounts.models import User
from apps.core import csp, jobs, tasks
from tests.conftest import empty_queue

pytestmark = pytest.mark.browser

PASSWORD = "a-long-test-password"


def test_admin_pages_work_under_their_policy(page, live_server, errors):
    cache.clear()
    User.objects.create_superuser("owner@example.com", PASSWORD)

    def clean():
        assert page.evaluate("window.violations") == []

    response = page.goto(f"{live_server.url}/admin/")
    expect(page).to_have_url(f"{live_server.url}/accounts/login/?next=%2Fadmin%2F")
    assert response.headers["content-security-policy"] == csp.STRICT
    clean()
    page.fill("input[name=login]", "owner@example.com")
    page.fill("input[name=password]", PASSWORD)
    page.get_by_role("button", name="Sign In").click()

    # allauth asks for the password once more before the set-up page.
    page.fill("input[name=password]", PASSWORD)
    page.get_by_role("button", name="Confirm").click()

    secret = page.locator("#authenticator_secret").input_value()
    qr = page.locator('img[src^="data:image/svg+xml"]')
    assert qr.evaluate("image => image.complete && image.naturalWidth > 0")
    clean()
    code = format_hotp_value(hotp_value(secret, int(time.time()) // 30))
    page.fill("input[name=code]", code)
    page.get_by_role("button", name="Activate").click()
    expect(page.get_by_role("heading", name="Recovery Codes")).to_be_visible()
    clean()

    response = page.goto(f"{live_server.url}/admin/")
    assert response.headers["content-security-policy"] == csp.ADMIN
    clean()

    # Add a person: the role boxes must work under the admin policy.
    page.goto(f"{live_server.url}/admin/accounts/user/add/")
    page.fill("input[name=email]", "staff@example.com")
    page.fill("input[name=password1]", PASSWORD)
    page.fill("input[name=password2]", PASSWORD)
    page.fill("input[name=mobile]", "(904) 555-0100")
    page.get_by_label("Staff", exact=True).check()
    clean()
    page.locator('[name="_save"]').click()
    expect(page.get_by_text("was added successfully")).to_be_visible()
    clean()
    added = User.objects.get(email="staff@example.com")
    assert (added.mobile, added.is_staff) == ("+19045550100", True)
    assert [group.name for group in added.groups.all()] == ["Staff"]

    # A flush does not empty the queue, and CI runs this once per browser.
    empty_queue()
    job = ProcrastinateJob.objects.get(pk=jobs.defer(tasks.heartbeat_rt, timestamp=0))
    with connection.cursor() as cursor:
        cursor.execute("UPDATE procrastinate_jobs SET status = 'failed' WHERE id = %s", [job.pk])
    for path in (
        "/admin/accounts/user/",
        f"/admin/accounts/user/{added.pk}/change/",
        "/admin/core/activityevent/",
        "/admin/auditlog/logentry/",
        f"/admin/procrastinate/procrastinatejob/{job.pk}/change/",
        "/admin/procrastinate/procrastinatejob/",
    ):
        page.goto(f"{live_server.url}{path}")
        clean()

    # Retry the failed job with the list's action bar.
    page.locator(f'input[name="_selected_action"][value="{job.pk}"]').check()
    page.locator('select[name="action"]').select_option("retry")
    page.get_by_role("button", name="Run").click()
    expect(page.get_by_text("1 failed job(s) queued again.")).to_be_visible()
    clean()
    job.refresh_from_db()
    assert job.status == "todo"
    assert errors == []
