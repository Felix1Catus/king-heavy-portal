"""Settings > Connect your accounts: a box for everything that waits on the owner."""

import logging

import pytest
from allauth.mfa.models import Authenticator
from auditlog.models import LogEntry
from django.contrib.auth.models import Permission
from django.core.cache import cache

from apps.chat import turnstile
from apps.consent.models import ConsentText
from apps.core import secrets
from apps.core.models import ActivityEvent, Secret, SiteSettings
from apps.messenger.models import MessengerSettings

PAGE = "/admin/core/sitesettings/connect/"
HOME = "/admin/"
KEYS = Secret.Name
MADE_UP = "made-up-key-value-7f3a"


@pytest.fixture(autouse=True)
def _fresh(db):
    cache.clear()
    SiteSettings.load()


def post(client, group, **values):
    """Post one group as the page does: what it shows now, with `values` on top."""
    form = next(e["form"] for e in client.get(PAGE).context["groups"] if e["group"].key == group)
    data = {"group": group}
    for name in form.fields:
        value = form[name].field.prepare_value(form[name].value())
        data[f"{group}-{name}"] = "" if value is None else value
    data.update({f"{group}-{name}": value for name, value in values.items()})
    return client.post(PAGE, data)


def entry(response, group):
    return next(e for e in response.context["groups"] if e["group"].key == group)


def states(response, group):
    return {row["item"].name: row["state"] for row in entry(response, group)["items"]}


def everything_recorded():
    """All that the activity log and change history hold, as text."""
    events = [str(e.data) + e.verb for e in ActivityEvent.objects.all()]
    changes = [f"{e.changes} {e.changes_text} {e.object_repr}" for e in LogEntry.objects.all()]
    return " ".join(events + changes)


def test_there_is_a_box_for_everything(client, sign_in):
    sign_in("Admin")
    page = client.get(PAGE)
    fields = {name for e in page.context["groups"] for name in e["form"].fields}
    assert fields == {
        *("legal_name", "ein", "postal_address", "office_phone"),
        *("email_from_alerts", "email_from_marketing", "email_reply_domain"),
        *("alert_extra_emails", "sms_from_alerts", "sms_from_marketing"),
        *("twilio_service_alerts", "twilio_service_marketing", "alert_main_number"),
        *("page_id", "privacy_url", "terms_url", "frame_ancestors", "turnstile_site_key"),
        *(KEYS.POSTMARK_SERVER_TOKEN, KEYS.TURNSTILE_SECRET, KEYS.GOOGLE_ADS_KEY),
        *(KEYS.TWILIO_ACCOUNT_SID, KEYS.TWILIO_API_KEY_SID),
        *(KEYS.TWILIO_API_KEY_SECRET, KEYS.TWILIO_AUTH_TOKEN),
        *(KEYS.META_APP_SECRET, KEYS.META_PAGE_TOKEN, KEYS.META_VERIFY_TOKEN),
    }
    text = page.content.decode()
    assert "Still missing" in text
    assert "does not start real sending" in text
    assert "/hooks/meta/messenger/" in text
    assert "/hooks/twilio/inbound/" in text
    assert "Make me a verify token" in text
    assert states(page, "company")["ein"] == "optional"
    assert states(page, "company")["legal_name"] == "missing"
    assert " style=" not in text.split('<div class="connect">')[1].split("</body>")[0]


def test_each_group_saves_only_itself(client, sign_in):
    sign_in("Admin")
    response = post(
        client,
        "company",
        legal_name="Example Rentals LLC",
        ein="00-0000000",
        postal_address="1 Example Road",
        office_phone="(904) 555-0101",
    )
    assert response["Location"] == f"{PAGE}?saved=company#company"
    row = SiteSettings.load()
    assert (row.legal_name, row.ein) == ("Example Rentals LLC", "00-0000000")
    assert row.office_phone == "+19045550101"
    assert "Company saved." in client.get(response["Location"]).content.decode()
    event = ActivityEvent.objects.get(verb="settings.changed")
    assert set(event.data["fields"]) == {"legal_name", "ein", "postal_address", "office_phone"}

    post(
        client, "website", privacy_url="example.com/privacy", frame_ancestors="https://example.com"
    )
    post(client, "email", email_from_alerts="Alerts@Example.com")
    post(client, "messenger", page_id="100000000000001")
    row = SiteSettings.load()
    assert row.privacy_url == "https://example.com/privacy"
    assert row.frame_ancestors == ["https://example.com"]
    assert row.email_from_alerts == "alerts@example.com"
    assert row.legal_name == "Example Rentals LLC"
    assert MessengerSettings.load().page_id == "100000000000001"


@pytest.mark.parametrize("wrong", ["000000000", "00-000000", "000-000000", "ab-cdefghi"])
def test_the_ein_is_checked(wrong, client, sign_in):
    sign_in("Admin")
    response = post(client, "company", ein=wrong, legal_name="Example Rentals LLC")
    assert response.status_code == 200
    assert "NN-NNNNNNN" in str(entry(response, "company")["form"].errors["ein"])
    row = SiteSettings.load()
    assert (row.ein, row.legal_name) == ("", "")  # nothing of the group is saved


def test_something_wrong_elsewhere_does_not_stop_a_group(client, sign_in):
    sign_in("Admin")
    # A number that is no longer allowed: test mode is on and it is not on the test list.
    SiteSettings.objects.update(alert_main_number="+19045550100", test_mode=True)
    assert post(client, "company", legal_name="Example Rentals LLC").status_code == 302
    assert SiteSettings.load().legal_name == "Example Rentals LLC"
    response = post(client, "texting")
    assert "test list" in str(entry(response, "texting")["form"].errors["alert_main_number"])


def test_keys_are_write_only_and_blank_keeps_them(client, sign_in, caplog):
    user = sign_in("Admin")
    caplog.set_level(logging.DEBUG)
    typed = {
        KEYS.TWILIO_ACCOUNT_SID: f"AC-{MADE_UP}-sid",
        KEYS.TWILIO_AUTH_TOKEN: f"{MADE_UP}-auth",
    }
    response = post(client, "texting", **typed)
    assert response.status_code == 302
    for name, value in typed.items():
        assert secrets.get(name) == value
        assert Secret.objects.get(name=name).updated_by == user
    assert Secret.objects.count() == 2
    page = client.get(PAGE)
    assert MADE_UP not in page.content.decode()
    assert states(page, "texting")[KEYS.TWILIO_AUTH_TOKEN] == "saved"
    assert states(page, "texting")[KEYS.TWILIO_API_KEY_SID] == "missing"

    before = bytes(Secret.objects.get(name=KEYS.TWILIO_AUTH_TOKEN).ciphertext)
    post(client, "texting", **{KEYS.TWILIO_API_KEY_SID: f"SK-{MADE_UP}-api"})
    assert bytes(Secret.objects.get(name=KEYS.TWILIO_AUTH_TOKEN).ciphertext) == before
    assert Secret.objects.count() == 3
    post(client, "texting", **{KEYS.TWILIO_AUTH_TOKEN: "made-up-replacement"})
    assert secrets.get(KEYS.TWILIO_AUTH_TOKEN) == "made-up-replacement"

    assert ActivityEvent.objects.filter(verb="secret.set").count() == 4
    assert MADE_UP not in everything_recorded()
    assert MADE_UP not in caplog.text


def test_a_refused_group_keeps_the_good_keys(client, sign_in):
    sign_in("Admin")
    typed = {KEYS.TWILIO_API_KEY_SECRET: MADE_UP, KEYS.TWILIO_ACCOUNT_SID: "hello-wrong"}
    # Test mode is on and this number is not on the test list: the first-time save.
    response = post(client, "texting", alert_main_number="+19045550100", **typed)
    assert response.status_code == 200
    assert secrets.get(KEYS.TWILIO_API_KEY_SECRET) == MADE_UP
    assert list(Secret.objects.values_list("name", flat=True)) == [KEYS.TWILIO_API_KEY_SECRET]
    assert SiteSettings.load().alert_main_number == ""
    text = response.content.decode()
    assert "These keys were saved: Twilio API key secret." in text
    assert MADE_UP not in text
    assert "hello-wrong" not in text
    errors = entry(response, "texting")["form"].errors
    assert "test list" in str(errors["alert_main_number"])
    assert "starts with AC" in str(errors[KEYS.TWILIO_ACCOUNT_SID])


@pytest.mark.parametrize(
    ("group", "field", "wrong"),
    [
        ("texting", KEYS.TWILIO_API_KEY_SID, "AC123"),
        ("texting", "twilio_service_alerts", "abc"),
        ("email", "email_reply_domain", "alerts@example.com"),
        ("email", "email_reply_domain", "https://reply.example.com/x y"),
        ("messenger", "page_id", "my page name"),
        ("website", "frame_ancestors", "https://www.example.com/contact"),
        ("website", "frame_ancestors", "http://example.com https://example.com"),
        ("website", "frame_ancestors", "yes"),
    ],
)
def test_wrong_values_are_refused(group, field, wrong, client, sign_in):
    sign_in("Admin")
    response = post(client, group, **{field: wrong})
    assert response.status_code == 200
    assert field in entry(response, group)["form"].errors
    assert not Secret.objects.exists()
    assert states(response, group)[field] != "saved"


def test_alerts_and_offers_need_their_own_number_and_service(client, sign_in):
    sign_in("Admin")
    response = post(
        client,
        "texting",
        sms_from_alerts="(904) 555-0102",
        sms_from_marketing="+19045550102",
        twilio_service_alerts="MG-one",
        twilio_service_marketing="MG-one",
    )
    errors = entry(response, "texting")["form"].errors
    assert {"sms_from_marketing", "twilio_service_marketing"} <= set(errors)


def test_the_wrong_alert_address_is_named(client, sign_in):
    sign_in("Admin")
    response = post(client, "email", alert_extra_emails="a@example.com; b@example.com")
    error = str(entry(response, "email")["form"].errors["alert_extra_emails"])
    assert "a@example.com; b@example.com" in error
    assert "commas" in error


def test_the_turnstile_secret_is_never_the_site_key(client, sign_in, settings):
    settings.TURNSTILE_SITE_KEY = ""
    sign_in("Admin")
    response = post(
        client, "optional", turnstile_site_key=MADE_UP, **{KEYS.TURNSTILE_SECRET: MADE_UP}
    )
    assert "secret key" in str(entry(response, "optional")["form"].errors["turnstile_site_key"])
    assert SiteSettings.load().turnstile_site_key == ""
    # Saved some other way, it still reaches no page.
    SiteSettings.objects.update(turnstile_site_key=MADE_UP)
    assert turnstile.site_key() == ""
    response = post(client, "optional")
    assert "turnstile_site_key" in entry(response, "optional")["form"].errors


def test_key_times_are_shown_in_business_time(client, sign_in):
    sign_in("Admin")
    post(client, "email", **{KEYS.POSTMARK_SERVER_TOKEN: MADE_UP})
    note = next(
        row["note"]
        for row in entry(client.get(PAGE), "email")["items"]
        if row["item"].name == KEYS.POSTMARK_SERVER_TOKEN
    )
    assert " EST by " in note or " EDT by " in note


def test_the_change_history_holds_everything_but_the_ein(client, sign_in):
    sign_in("Admin")
    post(
        client,
        "company",
        legal_name="Example Rentals LLC",
        ein="00-0000000",
        postal_address="1 Example Road",
        office_phone="(904) 555-0101",
    )
    post(client, "email", email_from_alerts="alerts@example.com")
    recorded = everything_recorded()
    assert "00-0000000" not in recorded
    for value in ("Example Rentals", "Example Road", "5550101", "alerts@"):
        assert value in recorded  # still there to look back on
    changed = set()
    for found in LogEntry.objects.get_for_object(SiteSettings.load()):
        changed |= set(found.changes_dict)
    assert {"legal_name", "ein", "email_from_alerts"} <= changed  # that they changed is kept


def test_an_error_report_shows_no_value(client, sign_in, monkeypatch, settings, mailoutbox):
    sign_in("Admin")
    client.raise_request_exception = False
    settings.ADMINS = [("", "owner@example.com")]

    def broken(value):
        raise RuntimeError("made-up failure")

    monkeypatch.setattr("apps.core.connect.secrets.encrypt", broken)
    seen = []
    from django.views.debug import ExceptionReporter

    original = ExceptionReporter.get_traceback_data

    def spy(self):
        data = original(self)
        seen.append(str(data["filtered_POST_items"]))
        seen.append(str([frame.get("vars") for frame in data["frames"]]))
        return data

    monkeypatch.setattr(ExceptionReporter, "get_traceback_data", spy)
    response = post(client, "texting", **{KEYS.TWILIO_AUTH_TOKEN: MADE_UP})
    assert response.status_code == 500
    assert seen
    assert MADE_UP not in " ".join(seen)


def test_without_an_authenticator_app_only_keys_are_held_back(client, sign_in):
    user = sign_in("Admin")
    Authenticator.objects.filter(user=user).delete()
    user.skipped_authenticator_at = "2026-01-01T00:00:00Z"
    user.save(update_fields=["skipped_authenticator_at"])
    page = client.get(PAGE)
    text = page.content.decode()
    assert "Keys cannot be saved yet" in text
    assert text.count("The box appears once your sign-in has an authenticator app") == 10
    assert "/accounts/2fa/totp/activate/" in text
    assert not [n for e in page.context["groups"] for n in e["form"].fields if n in KEYS.values]
    assert states(page, "texting")[KEYS.TWILIO_AUTH_TOKEN] == "missing"
    assert "Make me a verify token" not in text

    assert post(client, "company", legal_name="Example Rentals LLC").status_code == 302
    assert SiteSettings.load().legal_name == "Example Rentals LLC"

    forced = post(client, "texting", **{KEYS.TWILIO_AUTH_TOKEN: MADE_UP})
    assert forced.status_code == 200
    assert "authenticator app" in str(entry(forced, "texting")["form"].non_field_errors())
    assert not Secret.objects.exists()


def test_each_permission_opens_only_its_own_boxes(client, make_user):
    from tests.conftest import enrol

    for code, email in (("manage_settings", "a@example.com"), ("manage_secrets", "b@example.com")):
        user = make_user("Staff", email)
        user.user_permissions.add(Permission.objects.get(codename=code))
        enrol(user)
        client.force_login(user)
        page = client.get(PAGE)
        fields = {n for e in page.context["groups"] for n in e["form"].fields}
        keys = fields & set(KEYS.values)
        if code == "manage_settings":
            assert not keys
            assert "legal_name" in fields
            response = client.post(
                PAGE, {"group": "texting", f"texting-{KEYS.TWILIO_AUTH_TOKEN}": MADE_UP}
            )
            assert response.status_code == 200
            assert not Secret.objects.exists()
        else:
            assert keys == fields
            client.post(PAGE, {"group": "company", "company-legal_name": "Example Rentals LLC"})
            assert SiteSettings.load().legal_name == ""


@pytest.mark.parametrize("role", ["Staff", "Manager"])
def test_others_may_not_post(role, client, sign_in):
    sign_in(role)
    response = client.post(PAGE, {"group": "company", "company-legal_name": "Example"})
    assert response.status_code == 403
    assert SiteSettings.load().legal_name == ""


def test_an_unknown_group_is_refused(client, sign_in):
    sign_in("Admin")
    assert client.post(PAGE, {"group": "nope"}).status_code == 400


def test_consent_wording_is_linked_with_its_status(client, sign_in):
    sign_in("Admin")
    ConsentText.objects.create(key="sms_quote", body="Text me")
    text = client.get(PAGE).content.decode()
    assert "/admin/consent/consenttext/" in text
    assert "written, not published yet" in text
    assert "not written yet" in text


def test_home_points_to_the_page(client, sign_in):
    sign_in("Admin")
    text = client.get(HOME).content.decode()
    assert "Still to set up" in text
    assert f'class="portal-connect-link"><a href="{PAGE}"' in text.replace("\n", "").replace(
        "        ", ""
    )


def test_the_turnstile_key_typed_here_is_used(settings):
    settings.TURNSTILE_SITE_KEY = ""
    Secret.objects.create(
        name=KEYS.TURNSTILE_SECRET, ciphertext=secrets.encrypt("made-up-turnstile")
    )
    assert turnstile.site_key() == ""
    SiteSettings.objects.update(turnstile_site_key="made-up-site-key")
    assert turnstile.site_key() == "made-up-site-key"
    SiteSettings.objects.update(turnstile_site_key="")
    settings.TURNSTILE_SITE_KEY = "from-the-server"
    assert turnstile.site_key() == "from-the-server"
