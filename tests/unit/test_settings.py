"""S1: the settings split, the NAME_FILE helper and production's refusals."""

import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

from config.settings import base

ROOT = Path(__file__).resolve().parents[2]
PROVIDERS = ("PROVIDER_SMS", "PROVIDER_EMAIL")
SWITCHES = "print(s.FORCE_TEST_MODE, s.FAKE_DELIVERS, s.PROVIDER_SMS, s.PROVIDER_EMAIL)"


def prod_env(**changes):
    """A dummy production environment; a value of None removes the variable."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PROVIDER_", "DJANGO_"))}
    env |= {
        "DJANGO_SETTINGS_MODULE": "config.settings.prod",
        "DJANGO_SECRET_KEY": secrets.token_urlsafe(50),
        "DATABASE_URL": "postgresql://portal@db:5432/portal",
        "PUBLIC_BASE_URL": "https://portal.example.com",
        "ALLOWED_HOSTS": "portal.example.com,127.0.0.1",
        "PROVIDER_SMS": "fake",
        "PROVIDER_EMAIL": "fake",
    }
    env |= changes
    return {k: v for k, v in env.items() if v is not None}


def manage(*args, env):
    return subprocess.run(  # noqa: S603
        [sys.executable, "manage.py", *args], cwd=ROOT, env=env, capture_output=True, text=True
    )


def test_prod_passes_the_deploy_checks():
    run = manage("check", "--deploy", "--fail-level", "WARNING", env=prod_env())
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize("value", [None, ""])
def test_prod_refuses_to_start_without_a_provider(name, value):
    run = manage("check", env=prod_env(**{name: value}))
    assert run.returncode != 0
    assert f"Set {name} to 'fake' or 'live'" in run.stderr


@pytest.mark.parametrize("name", PROVIDERS)
def test_a_provider_is_only_fake_or_live(name):
    run = manage("check", env=prod_env(**{name: "Live "}))
    assert run.returncode != 0
    assert f"{name} must be 'fake' or 'live'" in run.stderr


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, "True False fake fake"),
        ({"FORCE_TEST_MODE": "1"}, "True False fake fake"),
        ({"FORCE_TEST_MODE": "no"}, "True False fake fake"),
        ({"FORCE_TEST_MODE": "0", "FAKE_DELIVERS": "1"}, "False True fake fake"),
    ],
)
def test_the_safety_switches_in_production(changes, expected):
    base_env = prod_env(FORCE_TEST_MODE=None, FAKE_DELIVERS=None)
    base_env.update(changes)
    run = manage("shell", "-c", f"from django.conf import settings as s; {SWITCHES}", env=base_env)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip().splitlines()[-1] == expected


def test_name_file_wins_over_name(tmp_path, monkeypatch):
    secret = tmp_path / "secret"
    secret.write_text("from-file\n")
    monkeypatch.setenv("SOME_KEY", "from-env")
    assert base.env("SOME_KEY") == "from-env"
    monkeypatch.setenv("SOME_KEY_FILE", str(secret))
    assert base.env("SOME_KEY") == "from-file"


def test_a_missing_name_file_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_KEY_FILE", str(tmp_path / "absent"))
    with pytest.raises(FileNotFoundError):
        base.env("SOME_KEY")


def test_database_url_and_separate_password():
    db = base.database("postgresql://portal@db:5432/portal", "p@ss:word/1")
    assert (db["USER"], db["PASSWORD"], db["HOST"], db["PORT"], db["NAME"]) == (
        "portal",
        "p@ss:word/1",
        "db",
        "5432",
        "portal",
    )
    assert base.database("postgresql://u:a%40b@h/n", "")["PASSWORD"] == "a@b"  # noqa: S105
