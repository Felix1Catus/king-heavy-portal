"""A5: the staff shell. What is logged, what the header says, retrying a job, sign-in addresses."""

from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from auditlog.models import LogEntry
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import RequestFactory
from procrastinate.contrib.django.models import ProcrastinateJob

from apps.accounts.models import User
from apps.core import activity, jobs, tasks
from apps.core.models import ActivityEvent, SiteSettings
from tests.conftest import PASSWORD, enrol, totp_code
from tests.db.test_user_admin import USERS, form_data

LOGIN = "/accounts/login/"
JOBS = "/admin/procrastinate/procrastinatejob/"


@pytest.fixture(autouse=True)
def _fresh_limits(db):
    cache.clear()  # login limits live in the database cache


def test_a_login_is_recorded_once_the_second_code_is_accepted(client, make_user):
    user = make_user("Admin")
    secret = enrol(user)
    credentials = {"login": user.email, "password": PASSWORD}
    code_step = client.post(f"{LOGIN}?next=/admin/", credentials)["Location"]
    assert not ActivityEvent.objects.exists()

    client.post(code_step, {"code": totp_code(secret)}, REMOTE_ADDR="198.51.100.7")
    [event] = ActivityEvent.objects.all()
    assert (event.verb, event.actor, event.ip) == ("login", user, "198.51.100.7")


@pytest.mark.parametrize(
    ("proxies", "forwarded", "expected"),
    [
        (0, "203.0.113.9", "192.0.2.1"),  # no proxy of ours: the header is the visitor's word
        (1, "203.0.113.9, 198.51.100.7", "198.51.100.7"),  # what our proxy appended
        (1, "nonsense", None),
        (1, "", "192.0.2.1"),
    ],
)
def test_the_logged_address_is_the_one_our_proxy_saw(settings, proxies, forwarded, expected):
    settings.ALLAUTH_TRUSTED_PROXY_COUNT = proxies
    request = RequestFactory().get("/", REMOTE_ADDR="192.0.2.1", HTTP_X_FORWARDED_FOR=forwarded)
    assert activity.client_ip(request) == expected


def test_a_settings_change_is_in_the_audit_log():
    row = SiteSettings.load()
    row.sending_paused = True
    row.save()
    entry = LogEntry.objects.get_for_object(row).first()
    assert entry.changes_dict["sending_paused"] == ["False", "True"]


def test_changes_to_people_name_who_made_them_and_carry_no_password(client, sign_in):
    admin = sign_in("Admin")
    changed = "another-long-passphrase-42"
    client.post(
        f"{USERS}add/",
        {
            "email": "new@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
            "groups": [Group.objects.get(name="Staff").pk],
        },
    )
    new = User.objects.get(email="new@example.com")
    first_hash = new.password
    response = client.post(
        f"{USERS}{new.pk}/password/",
        {"password1": changed, "password2": changed, "usable_password": "true"},
    )
    assert response.status_code == 302
    new.refresh_from_db()
    assert new.check_password(changed)

    entries = list(LogEntry.objects.get_for_object(new))
    assert {entry.actor for entry in entries} == {admin}
    assert any("groups" in entry.changes for entry in entries)  # the role given
    recorded = " ".join(f"{e.changes} {e.changes_text} {e.object_repr}" for e in entries)
    for secret in (PASSWORD, changed, first_hash, new.password, "md5$"):
        assert secret not in recorded


def test_the_header_says_that_nothing_is_real(client, sign_in, settings):
    sign_in("Staff")
    assert "TEST MODE · SMS: FAKE · EMAIL: FAKE" in client.get("/admin/").content.decode()

    SiteSettings.objects.update(test_mode=False, sending_paused=True)
    settings.PROVIDER_SMS = "not-fake"  # only the header reads it here
    page = client.get("/admin/").content.decode()
    assert "SENDING PAUSED · EMAIL: FAKE" in page
    assert "TEST MODE" not in page
    assert "SMS: FAKE" not in page

    settings.FORCE_TEST_MODE = True
    assert "TEST MODE" in client.get("/admin/").content.decode()


def test_an_admin_can_retry_a_failed_job(run_jobs, client, sign_in):
    admin = sign_in("Admin")
    jobs.defer(tasks.heartbeat_rt, timestamp=0)
    with mock.patch.object(tasks, "_beat", side_effect=RuntimeError("boom")):
        run_jobs()
    job = ProcrastinateJob.objects.get()
    assert job.status == "failed"
    retry = {"action": "retry", "_selected_action": [job.pk]}

    client.post(JOBS, retry)
    job.refresh_from_db()
    assert job.status == "todo"
    run_jobs()
    job.refresh_from_db()
    assert job.status == "succeeded"

    client.post(JOBS, retry)  # only failed jobs are queued again
    job.refresh_from_db()
    assert job.status == "succeeded"
    [event] = ActivityEvent.objects.filter(verb="job.retried")
    assert (event.actor, event.object_id) == (admin, str(job.pk))
    assert event.data == {"task": "core.heartbeat_rt"}

    sign_in("Manager")
    assert client.post(JOBS, retry).status_code == 403


def test_nobody_changes_their_own_sign_in_address(client, sign_in):
    user = sign_in("Staff")
    add = {"action_add": "", "email": "other@example.com"}
    assert client.post("/accounts/email/", add).status_code == 404
    assert not EmailAddress.objects.exists()
    user.refresh_from_db()
    assert user.email == "staff@example.com"


def test_an_address_an_admin_replaced_no_longer_signs_in(client, sign_in, make_user):
    sign_in("Admin")
    staff = make_user("Staff")
    EmailAddress.objects.create(user=staff, email=staff.email, verified=True, primary=True)
    client.post(f"{USERS}{staff.pk}/change/", form_data(staff, email="moved@example.com"))
    client.logout()

    client.post(LOGIN, {"login": "staff@example.com", "password": PASSWORD})
    assert "_auth_user_id" not in client.session
    client.post(LOGIN, {"login": "moved@example.com", "password": PASSWORD})
    assert "_auth_user_id" in client.session
