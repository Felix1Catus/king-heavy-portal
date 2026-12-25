"""A13: the machines and what they take, prices hidden by default, and the ZIP list."""

from decimal import Decimal
from pathlib import Path

import pytest
from auditlog.models import LogEntry
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction

from apps.catalog.models import Attachment, DeliveryZone, Equipment, Price, ZipCode

pytestmark = pytest.mark.django_db

SAMPLE = Path(__file__).parent / "fixtures" / "geonames_us_sample.txt"
LOADER = {"hammer", "grapple", "forks", "bucket"}


def takes(code):
    return set(Equipment.objects.get(code=code).attachments.values_list("code", flat=True))


def test_the_seed_says_what_each_machine_takes():
    assert sorted(Equipment.objects.values_list("code", flat=True)) == ["317g", "325g", "35p"]
    assert takes("317g") == LOADER
    assert takes("325g") == LOADER
    assert takes("35p") == {"hammer", "bucket"}


def test_no_price_is_shown_by_default():
    assert not Price.objects.filter(show_in_chat=True).exists()
    assert not DeliveryZone.objects.filter(show_in_chat=True).exists()
    machine = Equipment.objects.get(code="317g")
    price = Price.objects.create(equipment=machine, unit="day", amount=Decimal("1.00"))
    zone = DeliveryZone.objects.create(name="Near", fee_min=1, fee_max=2)
    assert (price.show_in_chat, zone.show_in_chat) == (False, False)


@pytest.mark.parametrize("path", ["price", "deliveryzone"])
def test_the_add_forms_start_unticked(client, sign_in, path):
    sign_in("Admin")
    page = client.get(f"/admin/catalog/{path}/add/")
    assert page.context["adminform"].form["show_in_chat"].value() is False


@pytest.mark.parametrize("targets", [(), ("equipment", "attachment")])
def test_a_price_is_for_one_thing(targets):
    things = {
        "equipment": Equipment.objects.get(code="35p"),
        "attachment": Attachment.objects.get(code="bucket"),
    }
    with pytest.raises(IntegrityError), transaction.atomic():
        Price.objects.create(unit="day", amount=1, **{name: things[name] for name in targets})


def test_one_price_per_thing_and_period():
    bucket = Attachment.objects.get(code="bucket")
    Price.objects.create(attachment=bucket, unit="day", amount=1)
    Price.objects.create(attachment=bucket, unit="week", amount=2)
    with pytest.raises(IntegrityError), transaction.atomic():
        Price.objects.create(attachment=bucket, unit="day", amount=3)  # equipment is null


def test_loading_zips_takes_florida_and_georgia(capsys):
    call_command("load_zips", str(SAMPLE))
    assert sorted(ZipCode.objects.values_list("zip", "state", "city")) == [
        ("31558", "GA", "Saint Marys"),
        ("32003", "FL", "Fleming Island"),  # a ZIP listed twice is taken once
        ("32205", "FL", "Jacksonville"),
    ]
    assert "GeoNames" in capsys.readouterr().out


def test_loading_again_updates_names_and_keeps_zones(tmp_path):
    zone = DeliveryZone.objects.create(name="West side")
    ZipCode.objects.create(zip="32205", state="FL", city="Old name", zone=zone)
    ZipCode.objects.create(zip="32099", state="FL", city="No longer listed")
    call_command("load_zips", str(SAMPLE))
    row = ZipCode.objects.get(zip="32205")
    assert (row.city, row.zone) == ("Jacksonville", zone)
    assert ZipCode.objects.filter(zip="32099").exists()


@pytest.mark.parametrize(
    "content", ["not\ta postal file\n", "US\t10001\tNew York\tNew York\tNY\n", ""]
)
def test_a_wrong_file_changes_nothing(tmp_path, content):
    wrong = tmp_path / "wrong.txt"
    wrong.write_text(content)
    with pytest.raises(CommandError):
        call_command("load_zips", str(wrong))
    assert not ZipCode.objects.exists()


def test_a_missing_file_is_said_plainly(tmp_path):
    with pytest.raises(CommandError, match="cannot be read"):
        call_command("load_zips", str(tmp_path / "nowhere.txt"))


def test_the_zip_screen_credits_geonames(client, sign_in):
    sign_in("Admin")
    page = client.get("/admin/catalog/zipcode/").content.decode()
    assert "GeoNames" in page
    assert "CC BY 4.0" in page


def test_an_admin_changes_what_a_machine_takes_and_it_is_logged(client, sign_in):
    admin = sign_in("Admin")
    machine = Equipment.objects.get(code="35p")
    everything = list(Attachment.objects.values_list("pk", flat=True))
    response = client.post(
        f"/admin/catalog/equipment/{machine.pk}/change/",
        {
            "code": "renamed",  # read only: ignored
            "name": "35P",
            "kind": machine.kind,
            "summary": "",
            "units": 1,
            "attachments": everything,
            "active": "on",
            "sort": 3,
        },
    )
    assert response.status_code == 302
    assert takes("35p") == LOADER
    entry = LogEntry.objects.get_for_object(machine).first()
    assert entry.actor == admin
    assert "attachments" in entry.changes_dict


@pytest.mark.parametrize("role", ["Manager", "Staff"])
def test_only_admins_reach_the_catalog(client, sign_in, role):
    sign_in(role)
    assert client.get("/admin/catalog/equipment/").status_code == 403
