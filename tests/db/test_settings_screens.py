"""A6: the settings page, and the test list and test mode that only the owner opens up."""

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.core.cache import cache
from django.utils import timezone

from apps.core.models import ActivityEvent, Secret, SiteSettings, TestAddress
from tests.conftest import PASSWORD, enrol, totp_code

SETTINGS = "/admin/core/sitesettings/1/change/"
TEST_MODE = "/admin/core/sitesettings/test-mode/"
LIST = "/admin/core/testaddress/"
MAIN = "+19045550100"


@pytest.fixture(autouse=True)
def _fresh(db):
    cache.clear()  # try limits and used codes live in the database cache
    SiteSettings.load()


@pytest.fixture
def signed_in(client, make_user):
    """signed_in(role): as `sign_in`, but returns what the re-check asks for."""

    def sign(role):
        user = make_user(role)
        secret = enrol(user)
        client.force_login(user)
        return lambda: {"password": PASSWORD, "code": totp_code(secret)}

    return sign


def changes():
    """The activity log without the sign-ins."""
    return ActivityEvent.objects.exclude(verb="login")


def listed(number=MAIN):
    return TestAddress.objects.create(channel="sms", address=number)


def save_settings(client, **changes):
    """Post the settings page as it stands, with `changes`."""
    form = client.get(SETTINGS).context["adminform"].form
    data = {}
    for name in form.fields:
        value = form[name].field.prepare_value(form[name].value())
        if value is not None and value is not False:
            data[name] = value
    return client.post(SETTINGS, data | changes)


def errors_of(response):
    assert response.status_code == 200, "the page should be shown again"
    return response.context["adminform"].form.errors


def test_the_page_offers_every_setting_but_test_mode(client, signed_in):
    signed_in("Admin")
    form = client.get(SETTINGS).context["adminform"].form
    not_typed = {"id", "test_mode", "alert_main_number_tested_at"}
    assert set(form.fields) == {f.name for f in SiteSettings._meta.fields} - not_typed
    assert client.get("/admin/core/sitesettings/")["Location"] == SETTINGS


def test_numbers_and_addresses_are_stored_normalised(client, signed_in):
    signed_in("Admin")
    listed()
    response = save_settings(
        client,
        office_phone="(904) 555-0101",
        alert_main_number="904.555.0100",
        sms_from_alerts="1 904 555 0102",
        sms_from_marketing="904-555-0103",
        email_from_alerts="Alerts@Example.COM",
        alert_extra_emails="Boss@Example.com,boss@example.com",
        privacy_url="example.com/privacy",
    )
    assert response.status_code == 302
    row = SiteSettings.load()
    assert row.office_phone == "+19045550101"
    assert row.alert_main_number == MAIN
    assert (row.sms_from_alerts, row.sms_from_marketing) == ("+19045550102", "+19045550103")
    assert row.email_from_alerts == "alerts@example.com"
    assert row.alert_extra_emails == ["boss@example.com"]
    assert row.privacy_url == "https://example.com/privacy"


@pytest.mark.parametrize(
    "number",
    [
        "+1 800 555 0100",  # toll-free
        "+44 7700 900123",  # not a US number
        "904 555 0100 x12",
        "call the office",
    ],
)
def test_the_main_number_must_be_able_to_get_texts(client, signed_in, number):
    signed_in("Admin")
    assert "alert_main_number" in errors_of(save_settings(client, alert_main_number=number))
    assert SiteSettings.load().alert_main_number == ""


@pytest.mark.parametrize("sender", ["sms_from_alerts", "sms_from_marketing"])
def test_the_main_number_cannot_be_a_sending_number(client, signed_in, sender):
    signed_in("Admin")
    listed()
    response = save_settings(client, alert_main_number=MAIN, **{sender: "(904) 555-0100"})
    assert "cannot be one of the sending numbers" in str(errors_of(response))
    assert SiteSettings.load().alert_main_number == ""


@pytest.mark.parametrize("forced", [False, True])
def test_in_test_mode_the_main_number_must_be_on_the_test_list(client, signed_in, settings, forced):
    signed_in("Admin")
    settings.FORCE_TEST_MODE = forced
    SiteSettings.objects.update(test_mode=not forced)  # either one alone is test mode
    TestAddress.objects.create(channel="email", address="team@example.com")
    assert "test list" in str(errors_of(save_settings(client, alert_main_number=MAIN)))
    listed()
    assert save_settings(client, alert_main_number=MAIN).status_code == 302


def test_a_new_main_number_has_not_been_tested(client, signed_in):
    signed_in("Admin")
    listed()
    listed("+19045550104")
    save_settings(client, alert_main_number=MAIN)
    SiteSettings.objects.update(alert_main_number_tested_at="2026-01-01T00:00Z")

    save_settings(client, legal_name="King Heavy Equipment LLC")
    assert SiteSettings.load().alert_main_number_tested_at is not None
    save_settings(client, alert_main_number="+19045550104")
    assert SiteSettings.load().alert_main_number_tested_at is None


def test_looser_marketing_limits_are_an_error_on_the_page(client, signed_in):
    signed_in("owner")
    response = save_settings(client, marketing_end="21:00", marketing_cap_24h=4)
    assert "Marketing hours must be within" in str(errors_of(response))
    assert "Marketing caps may be at most" in str(errors_of(response))
    assert str(SiteSettings.load().marketing_end) == "20:00:00"


def test_an_unknown_time_zone_is_refused(client, signed_in):
    signed_in("Admin")
    assert "business_tz" in errors_of(save_settings(client, business_tz="Florida/Jacksonville"))


def test_a_settings_change_is_logged_with_who_made_it(client, signed_in):
    signed_in("Admin")
    save_settings(client, sending_paused="on", paused_reason="checking")
    row = SiteSettings.load()
    entry = LogEntry.objects.get_for_object(row).first()
    assert entry.actor.email == "admin@example.com"
    assert set(entry.changes_dict) == {"sending_paused", "paused_reason"}
    [event] = ActivityEvent.objects.filter(verb="settings.changed")
    assert sorted(event.data["fields"]) == ["paused_reason", "sending_paused"]


@pytest.mark.parametrize("posted", [{"test_mode": ""}, {"test_mode": "off"}, {}])
def test_an_admin_cannot_turn_test_mode_off(client, signed_in, posted):
    check = signed_in("Admin")
    assert save_settings(client, legal_name="King Heavy", **posted).status_code == 302
    assert client.get(TEST_MODE).status_code == 403
    assert client.post(TEST_MODE, check()).status_code == 403
    assert SiteSettings.load().test_mode is True


@pytest.mark.parametrize("role", ["Admin", "Manager", "Staff"])
def test_only_the_owner_adds_or_changes_the_test_list(client, signed_in, role):
    entry = listed()
    check = signed_in(role)
    new = {"channel": "sms", "address": "+19045550105", "label": "", **check()}
    assert client.get(f"{LIST}add/").status_code == 403
    assert client.post(f"{LIST}add/", new).status_code == 403
    assert client.post(f"{LIST}{entry.pk}/change/", new).status_code == 403
    assert list(TestAddress.objects.values_list("address", flat=True)) == [MAIN]


def test_the_owner_adds_an_address_with_password_and_code(
    client, signed_in, django_capture_on_commit_callbacks
):
    check = signed_in("owner")
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            f"{LIST}add/",
            {"channel": "sms", "address": "(904) 555-0105", "label": "my phone", **check()},
        )
    assert response.status_code == 302
    entry = TestAddress.objects.get()
    assert (entry.address, entry.label) == ("+19045550105", "my phone")
    [event] = ActivityEvent.objects.filter(verb="testaddress.added")
    assert (event.actor.email, event.data["address"]) == ("owner@example.com", "+19045550105")
    [sent] = mail.outbox
    assert sent.to == ["owner@example.com"]
    assert "added sms +19045550105" in sent.body


@pytest.mark.parametrize("wrong", ["password", "code"])
@pytest.mark.parametrize("page", ["add", "change", "test mode"])
def test_a_wrong_password_or_code_changes_nothing(client, signed_in, page, wrong):
    entry = listed()
    check = signed_in("owner")
    answers = check()
    answers[wrong] = (
        "not-it" if wrong == "password" else f"{(int(answers['code']) + 500_000) % 1_000_000:06}"
    )
    url = {"add": f"{LIST}add/", "change": f"{LIST}{entry.pk}/change/", "test mode": TEST_MODE}
    data = {"channel": "sms", "address": "+19045550105", "label": "", **answers}
    response = client.post(url[page], data)
    assert response.status_code == 200
    assert "The password or the code is not right." in response.content.decode()
    assert list(TestAddress.objects.values_list("address", flat=True)) == [MAIN]
    assert SiteSettings.load().test_mode is True
    assert not changes().exists()


@pytest.mark.parametrize("answers", [{}, {"password": PASSWORD, "code": "000000"}])
@pytest.mark.parametrize("page", ["add", "change", "test mode", "provider key"])
def test_without_an_authenticator_nothing_is_lifted(client, make_user, page, answers):
    """Someone who skipped setting one up is told to, not that the password is wrong."""
    entry = listed()
    owner = make_user("owner")
    owner.skipped_authenticator_at = timezone.now()
    owner.save()
    client.force_login(owner)
    url = {
        "add": f"{LIST}add/",
        "change": f"{LIST}{entry.pk}/change/",
        "test mode": TEST_MODE,
        "provider key": "/admin/core/secret/add/",
    }
    data = {"channel": "sms", "address": "+19045550105", "label": "", **answers}
    if page == "provider key":
        data = {"name": "turnstile_secret", "value": "made-up-key"}
    response = client.post(url[page], data)
    assert response.status_code == 200
    content = response.content.decode()
    assert "This change needs an authenticator app." in content
    assert '<a href="/accounts/2fa/totp/activate/">Set one up</a>' in content
    assert "The password or the code is not right." not in content
    assert list(TestAddress.objects.values_list("address", flat=True)) == [MAIN]
    assert SiteSettings.load().test_mode is True
    assert not Secret.objects.exists()
    assert not changes().exists()


def test_tries_are_limited(client, signed_in):
    check = signed_in("owner")
    for _ in range(5):
        client.post(TEST_MODE, {"password": "not-it", "code": "000000"})
    response = client.post(TEST_MODE, check())  # the right answers, too late
    assert "Too many tries" in response.content.decode()
    assert SiteSettings.load().test_mode is True


def test_a_test_list_entry_must_be_usable(client, signed_in):
    check = signed_in("owner")
    data = {"channel": "sms", "address": "+1 800 555 0100", "label": "", **check()}
    response = client.post(f"{LIST}add/", data)
    assert "address" in errors_of(response)
    assert not TestAddress.objects.exists()


def test_the_owner_turns_test_mode_off_and_on(
    client, signed_in, django_capture_on_commit_callbacks
):
    check = signed_in("owner")
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(TEST_MODE, check())  # the switch left off
    assert response["Location"] == SETTINGS
    assert SiteSettings.load().test_mode is False
    cache.clear()  # a code works once
    with django_capture_on_commit_callbacks(execute=True):
        client.post(TEST_MODE, {"test_mode": "on", **check()})
    assert SiteSettings.load().test_mode is True
    verbs = changes().order_by("pk").values_list("verb", flat=True)
    assert list(verbs) == ["test_mode.off", "test_mode.on"]
    assert [message.subject for message in mail.outbox] == [
        "Portal: test mode turned off",
        "Portal: test mode turned on",
    ]


def test_removing_from_the_list_needs_no_code_and_is_logged(
    client, signed_in, django_capture_on_commit_callbacks
):
    first, second = listed(), listed("+19045550105")
    signed_in("owner")  # there to be mailed
    signed_in("Admin")
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"{LIST}{first.pk}/delete/", {"post": "yes"})
        client.post(
            LIST, {"action": "delete_selected", "_selected_action": [second.pk], "post": "yes"}
        )
    assert not TestAddress.objects.exists()
    events = ActivityEvent.objects.filter(verb="testaddress.removed")
    assert sorted(e.data["address"] for e in events) == [MAIN, "+19045550105"]
    assert [message.to for message in mail.outbox] == [["owner@example.com"]] * 2


def test_an_error_report_shows_no_posted_value(client, signed_in, settings, monkeypatch):
    from apps.core.admin import TestAddressAdmin

    def fail(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(TestAddressAdmin, "save_model", fail)
    settings.ADMINS = [("Ops", "ops@example.com")]
    client.raise_request_exception = False
    check = signed_in("owner")
    answers = check()
    data = {"channel": "sms", "address": "+19045550105", "label": "", **answers}
    assert client.post(f"{LIST}add/", data).status_code == 500
    [report] = mail.outbox
    assert "password = '********************'" in report.body
    for value in (answers["password"], "+19045550105"):
        assert value not in report.body
