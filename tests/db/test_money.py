"""Lead outcomes and the money page."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.leads.google_ads import TEST_FLAG
from apps.leads.models import Lead, Spend, business_today
from apps.leads.money import channel_of, report

from .test_leads_tab import form_data

pytestmark = pytest.mark.django_db(serialized_rollback=True)

MONEY = "/admin/leads/spend/money/"


def lead(**fields):
    fields.setdefault("phone", "+19045550142")
    return Lead.objects.create(**fields)


def mark(client, row, status, **data):
    url = reverse("admin:leads_lead_mark", args=[row.pk])
    response = client.post(url, {"status": status, **data})
    row.refresh_from_db()
    return response


def test_converting_records_who_when_and_how_much(client, sign_in):
    row = lead()
    user = sign_in("Staff")
    mark(client, row, "converted", rental_amount="$1,250.50")
    assert row.rental_amount == Decimal("1250.50")
    assert row.converted_by == user
    assert row.assigned_to == user
    assert row.converted_at
    assert row.first_contacted_at


def test_a_correction_takes_it_off_the_books(client, sign_in):
    row = lead()
    sign_in("Staff")
    mark(client, row, "converted", rental_amount="300")
    mark(client, row, "pending")
    assert (row.status, row.converted_at, row.converted_by) == ("pending", None, None)


@pytest.mark.parametrize("typed", ["abc", "-5", "NaN", "Infinity", "1e20"])
def test_a_bad_amount_changes_nothing(typed, client, sign_in):
    row = lead()
    sign_in("Staff")
    mark(client, row, "converted", rental_amount=typed)
    assert (row.status, row.rental_amount, row.converted_at) == ("new", None, None)


@pytest.mark.parametrize("status", ["pending", "inquiring"])
def test_the_new_outcomes_count_as_spoken_to(status, client, sign_in):
    row = lead()
    sign_in("Staff")
    mark(client, row, status)
    assert row.status == status
    assert row.first_contacted_at


@pytest.mark.parametrize(
    ("source", "tracking", "channel"),
    [
        ("chat", {}, "website"),
        ("chat", {"gclid": "x"}, "google_ads"),
        ("google_ads_form", {}, "google_ads"),
        ("chat", {"fbclid": "x"}, "facebook"),
        ("messenger", {}, "facebook"),
        ("phone", {}, "phone"),
        ("manual", {}, "other"),
        ("chat", {"utm_medium": "Email"}, "campaigns"),
    ],
)
def test_each_lead_has_one_channel(source, tracking, channel):
    assert channel_of(source, tracking) == channel


def test_the_report_sets_spend_against_rentals():
    Spend.objects.create(channel="google_ads", amount=Decimal(100))
    Spend.objects.create(
        channel="google_ads",
        amount=Decimal(999),
        spent_on=timezone.localdate() - timedelta(days=60),
    )
    lead(source="google_ads_form", status="converted", rental_amount=Decimal(350))
    lead(source="chat", tracking={"gclid": "a"}, status="inquiring")
    lead(source="chat", status="converted")  # no amount typed
    lead(source="google_ads_form", status="converted", tracking={TEST_FLAG: True})

    rows, total = report("30")

    ads = next(row for row in rows if row["title"] == "Google Ads")
    assert (ads["spend"], ads["back"], ads["leads"], ads["converted"]) == (100, 350, 2, 1)
    assert (ads["inquiring"], ads["responded"], ads["rate"]) == (1, 2, 50)
    assert (ads["per_dollar"], ads["cost_each"]) == (Decimal("3.5"), 100)
    assert (total["leads"], total["no_amount"], total["spend"]) == (3, 1, 100)
    assert report("all")[1]["spend"] == 1099


def test_spend_dated_ahead_is_refused_and_never_counted():
    ahead = Spend(channel="other", amount=Decimal(5), spent_on=business_today() + timedelta(days=9))
    with pytest.raises(ValidationError):
        ahead.full_clean()
    ahead.save()
    assert report("30")[1]["spend"] == 0
    assert report("all")[1]["spend"] == 0


def test_a_zero_amount_can_be_edited(client, sign_in):
    row = lead(rental_amount=Decimal(0))
    sign_in("Staff")
    url = reverse("admin:leads_lead_change", args=[row.pk])
    data = form_data(client.get(url)) | {"rental_amount": "500"}
    assert client.post(url, data).status_code == 302
    row.refresh_from_db()
    assert row.rental_amount == 500


@pytest.mark.parametrize(("role", "status"), [("Manager", 200), ("Admin", 200), ("Staff", 403)])
def test_money_is_for_managers_and_admins(role, status, client, sign_in):
    lead()
    sign_in(role)
    assert client.get(MONEY).status_code == status
    assert client.get(MONEY + "?days=junk").status_code == status
    assert (MONEY in client.get("/admin/").content.decode()) == (status == 200)
