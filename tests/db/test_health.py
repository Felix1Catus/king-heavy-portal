"""S4: /healthz/web answers ok or fail, and nothing else."""

from unittest import mock

import pytest
from django.db import OperationalError, connection

pytestmark = pytest.mark.django_db


def test_healthz_web_is_ok_with_a_database(client):
    response = client.get("/healthz/web")
    assert (response.status_code, response.content) == (200, b"ok")
    assert client.head("/healthz/web").status_code == 200
    assert client.post("/healthz/web").status_code == 405


def test_healthz_web_fails_without_a_database(client):
    broken = OperationalError("password authentication failed for user portal")
    with mock.patch.object(connection, "cursor", side_effect=broken):
        response = client.get("/healthz/web")
    assert (response.status_code, response.content) == (503, b"fail")
