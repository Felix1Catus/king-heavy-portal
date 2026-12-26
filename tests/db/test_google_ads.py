"""The Google Ads lead form webhook. Made-up people only."""

import json

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.contacts.models import Contact
from apps.contacts.services import add_method
from apps.core import secrets
from apps.core.models import Secret
from apps.leads.models import Alert, Lead

from .alert_helpers import site

URL = "/hooks/google-ads/lead-form/"
KEY = "made-up-webhook-key"


@pytest.fixture
def key(db):
    Secret.objects.create(name="google_ads_key", ciphertext=secrets.encrypt(KEY))


def payload(columns=None, **fields):
    columns = columns or {
        "FULL_NAME": "Dana Reyes",
        "PHONE_NUMBER": "+19045550161",
        "EMAIL": "dana@example.com",
        "POSTAL_CODE": "32205",
        "what_machine": "A mini excavator",
    }
    return {
        "lead_id": "lead-1",
        "google_key": KEY,
        "gcl_id": "TEST-gclid",
        "campaign_id": 123,
        "user_column_data": [{"column_id": k, "string_value": v} for k, v in columns.items()],
        **fields,
    }


def post(client, body):
    return client.post(URL, json.dumps(body), content_type="application/json")


def test_a_lead_is_saved_once_and_the_team_told(client, key, make_user, run_jobs):
    site()
    make_user("Staff", "sam@example.com")
    contact = Contact.objects.create(first_name="Dana")
    add_method(contact, "phone", "+19045550161")
    for _ in range(2):
        response = post(client, payload())
        assert (response.status_code, response.json()) == (200, {})
    lead = Lead.objects.get()
    assert (lead.source, lead.name, lead.phone, lead.email, lead.zip) == (
        "google_ads_form",
        "Dana Reyes",
        "+19045550161",
        "dana@example.com",
        "32205",
    )
    assert lead.contact == contact
    assert lead.complete
    assert lead.is_uncontacted
    assert lead.tracking == {"gclid": "TEST-gclid", "campaign_id": "123"}
    assert "what_machine: A mini excavator" in lead.job_notes
    run_jobs()
    assert Alert.objects.filter(lead=lead, kind="new_lead").count() == 2  # sam and the number


@pytest.mark.parametrize("given", ["wrong", "", None, "né"])
def test_a_wrong_key_is_refused(given, client, key):
    assert post(client, payload(google_key=given)).status_code == 401
    assert not Lead.objects.exists()


@pytest.mark.django_db
def test_without_a_saved_key_google_is_asked_to_send_again(client):
    assert post(client, payload()).status_code == 503


@pytest.mark.parametrize("body", [b"not json", b"[]", b"\xff"])
def test_nonsense_is_refused(body, client, key):
    assert client.post(URL, body, content_type="application/json").status_code == 400


def test_other_refusals(client, key):
    assert client.get(URL).status_code == 405
    assert post(client, payload(lead_id="")).status_code == 400
    assert post(client, payload(padding="x" * 70_000)).status_code == 413


def test_a_lead_with_an_unreadable_number_is_still_kept(client, key):
    post(client, payload({"FIRST_NAME": "Lee", "PHONE_NUMBER": "555 12"}, lead_id="a"))
    post(client, payload({"FULL_NAME": "No Contact"}, lead_id="b"))
    bad, none = Lead.objects.order_by("pk")
    assert (bad.phone, bad.name) == ("555 12", "Lee")
    assert "Phone as typed: 555 12" in bad.job_notes
    assert none.phone == "not given"


def test_googles_test_data_is_kept_but_chases_nobody(client, key, run_jobs):
    site()
    body = payload({"EMAIL": "test@example.com"}, is_test=True)
    assert post(client, body).status_code == 200
    lead = Lead.objects.get()
    assert lead.name == "TEST"
    assert not lead.is_uncontacted
    run_jobs()
    assert not Alert.objects.exists()


@pytest.mark.parametrize("page", ["changelist", "add"])
def test_the_address_to_paste_is_on_the_provider_keys_page(page, client, sign_in, settings):
    settings.PUBLIC_BASE_URL = "https://portal.example.com"
    sign_in("Admin")
    shown = client.get(reverse(f"admin:core_secret_{page}")).content.decode()
    assert f"https://portal.example.com{URL}" in shown


def test_a_deeply_nested_body_is_refused_not_crashed(client, db):
    response = client.post(URL, "[" * 60000, content_type="application/json")
    assert response.status_code == 400


def test_the_503_before_a_key_is_saved_mails_no_error(client, db, mailoutbox, settings, caplog):
    settings.ADMINS = [("", "admin@example.com")]
    assert post(client, payload()).status_code == 503
    assert not [r for r in caplog.records if r.name == "django.request"]
    assert mailoutbox == []


def test_a_lead_with_an_unreadable_phone_can_still_be_worked(client, key):
    site()
    post(client, payload({"PHONE_NUMBER": "call the yard"}))
    lead = Lead.objects.get()
    lead.status = Lead.Status.CONTACTED
    lead.full_clean()  # what the lead's page runs before it saves
    lead.phone = "still not a number"
    with pytest.raises(ValidationError):
        lead.full_clean()
