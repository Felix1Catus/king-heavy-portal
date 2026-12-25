"""A1: the settings row the database guards, and the other core tables."""

from datetime import time

import pytest
from django.db import IntegrityError, transaction

from apps.core.models import Channel, RateCounter, SiteSettings, TestAddress

pytestmark = pytest.mark.django_db

SENDER = "+19045550190"


def change(**values):
    """Write straight to the row, as anything that skips model validation would."""
    SiteSettings.load()
    with transaction.atomic():
        SiteSettings.objects.filter(pk=1).update(**values)


def test_test_mode_is_on_until_someone_turns_it_off():
    settings_row = SiteSettings.load()
    assert settings_row.test_mode is True
    assert settings_row.sending_paused is False
    assert settings_row.marketing_sms_enabled is False
    assert SiteSettings.load().pk == 1
    assert SiteSettings.objects.count() == 1


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"marketing_start": time(8, 59)}, "sitesettings_marketing_hours"),
        ({"marketing_end": time(20, 1)}, "sitesettings_marketing_hours"),
        (
            {"marketing_start": time(12), "marketing_end": time(12)},
            "sitesettings_marketing_hours",
        ),
        ({"marketing_cap_24h": 4}, "sitesettings_marketing_caps"),
        ({"marketing_cap_30d": 5}, "sitesettings_marketing_caps"),
        (
            {"alert_main_number": SENDER, "sms_from_alerts": SENDER},
            "sitesettings_main_number_not_a_sender",
        ),
        (
            {"alert_main_number": SENDER, "sms_from_marketing": SENDER},
            "sitesettings_main_number_not_a_sender",
        ),
    ],
)
def test_the_database_refuses_looser_values(values, constraint):
    with pytest.raises(IntegrityError, match=constraint):
        change(**values)


def test_the_database_allows_stricter_values():
    change(
        marketing_start=time(10),
        marketing_end=time(19),
        marketing_cap_24h=1,
        marketing_cap_30d=2,
        alert_main_number="+19045550100",
        sms_from_alerts=SENDER,
        sms_from_marketing="+19045550191",
    )


def test_there_is_only_one_settings_row():
    SiteSettings.load()
    with pytest.raises(IntegrityError, match="sitesettings_single_row"), transaction.atomic():
        SiteSettings.objects.create(pk=2)


def test_an_address_is_on_the_test_list_once_per_channel():
    TestAddress.objects.create(channel=Channel.SMS, address="+19045550100")
    TestAddress.objects.create(channel=Channel.EMAIL, address="+19045550100")
    with pytest.raises(IntegrityError, match="testaddress_unique"), transaction.atomic():
        TestAddress.objects.create(channel=Channel.SMS, address="+19045550100")


def test_a_rate_counter_counts_up_in_one_statement():
    from django.db import connection
    from django.utils import timezone

    window = timezone.now().replace(second=0, microsecond=0)
    bump = (
        "INSERT INTO core_ratecounter (key, window_start, n) VALUES (%s, %s, 1) "
        "ON CONFLICT (key, window_start) DO UPDATE SET n = core_ratecounter.n + 1 RETURNING n"
    )
    with connection.cursor() as cursor:
        counts = []
        for _ in range(3):
            cursor.execute(bump, ["starts:ip", window])
            counts.append(cursor.fetchone()[0])
    assert counts == [1, 2, 3]
    assert RateCounter.objects.get().n == 3
