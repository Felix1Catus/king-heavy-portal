"""The server scripts of ops/, run against stand-ins for gcloud, docker and the rest.

Nothing here touches a cloud, a server or a container: each stand-in only records how it was called.
"""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.stubs import Stubs

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "ops"
SCRIPTS = sorted(OPS.glob("**/*.sh"))


@pytest.fixture
def stubs(tmp_path):
    return Stubs(tmp_path)


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_a_script_parses_and_may_be_run(script):
    run = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)  # noqa: S603, S607
    assert run.returncode == 0, run.stderr
    assert os.access(script, os.X_OK)


def test_shellcheck_finds_nothing():
    if not shutil.which("shellcheck"):
        pytest.skip("shellcheck is not installed (GitHub's runners have it)")
    run = subprocess.run(  # noqa: S603
        ["shellcheck", *map(str, SCRIPTS)],  # noqa: S607
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout


@pytest.mark.parametrize("guide", ["ops/gcp.md", "docs/RUNBOOK.md"])
def test_the_shell_blocks_of_the_guides_parse(guide):
    blocks = re.findall(r"```bash\n(.*?)```", (OPS.parent / guide).read_text(), re.DOTALL)
    assert blocks
    for block in blocks:
        run = subprocess.run(["bash", "-n"], input=block, capture_output=True, text=True)  # noqa: S603, S607
        assert run.returncode == 0, f"{run.stderr}\n{block}"


# fetch-secrets.sh

SECRET_FILES = {  # file: (owner, group, mode), as platform.md section 6 lists them
    "django_secret_key": (10001, 10001, 0o400),
    "db_password": (10001, 999, 0o440),
    "pg_superuser_password": (999, 999, 0o400),
    "field_keys": (10001, 10001, 0o400),
    "anymail_webhook_secret": (10001, 10001, 0o400),
}
# Prints "value-of-<secret name>"; FAIL and EMPTY name a secret that goes wrong.
GCLOUD = """
last=${!#}
name=${last#--secret=}
[ "$name" != "${FAIL:-}" ] || { echo "PERMISSION_DENIED" >&2; exit 1; }
[ "$name" = "${EMPTY:-}" ] || printf 'value-of-%s' "$name"
"""


@pytest.fixture
def secrets_dir(tmp_path):
    return tmp_path / "secrets"


@pytest.fixture
def fetch(stubs, secrets_dir):
    stubs.add("gcloud", GCLOUD)
    stubs.add("chown")  # only root may give files away

    def run(**env):
        return stubs.run(OPS / "fetch-secrets.sh", SECRETS_DIR=str(secrets_dir), **env)

    return run


def test_the_secret_files_get_their_values_owners_and_modes(fetch, stubs, secrets_dir):
    run = fetch()
    assert run.returncode == 0, run.stderr
    assert sorted(path.name for path in secrets_dir.iterdir()) == sorted(SECRET_FILES)
    assert stat.S_IMODE(secrets_dir.stat().st_mode) == 0o700
    given = {}
    for call in stubs.calls:
        if call.startswith("chown "):
            _, owner, path = call.split()
            given[Path(path).name] = owner
    for name, (owner, group, mode) in SECRET_FILES.items():
        path = secrets_dir / name
        assert path.read_text() == f"value-of-portal-{name.replace('_', '-')}"
        assert stat.S_IMODE(path.stat().st_mode) == mode, name
        assert given[name] == f"{owner}:{group}", name
    assert "value-of" not in run.stdout + run.stderr + "\n".join(stubs.calls)


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give a file to another user")
def test_as_root_the_owners_really_change(stubs, secrets_dir):
    stubs.add("gcloud", GCLOUD)
    run = stubs.run(OPS / "fetch-secrets.sh", SECRETS_DIR=str(secrets_dir))
    assert run.returncode == 0, run.stderr
    for name, (owner, group, _) in SECRET_FILES.items():
        status = (secrets_dir / name).stat()
        assert (status.st_uid, status.st_gid) == (owner, group), name


@pytest.mark.parametrize("trouble", ["FAIL", "EMPTY"])
def test_one_secret_that_cannot_be_read_changes_nothing(fetch, secrets_dir, trouble):
    secrets_dir.mkdir()
    old = secrets_dir / "django_secret_key"
    old.write_text("old")
    run = fetch(**{trouble: "portal-field-keys"})  # fetched after three others
    assert run.returncode != 0
    assert [path.name for path in secrets_dir.iterdir()] == ["django_secret_key"]
    assert old.read_text() == "old"


def test_a_second_run_replaces_the_files(fetch, secrets_dir):
    assert fetch().returncode == 0
    run = fetch()
    assert run.returncode == 0, run.stderr
    assert len(list(secrets_dir.iterdir())) == len(SECRET_FILES)


# What ops/gcp.md section 7 and a restore make: none of it may reach git or an image.
LOOSE = ("portal-backup-PRIVATE.asc", "ops/private.asc", "dump.gpg", "ops/dump.bin", "a.dump")


def test_keys_and_dumps_left_in_the_checkout_are_ignored():
    def ignored(name):
        command = ["git", "check-ignore", "-q", "--no-index", name]
        return subprocess.run(command, cwd=ROOT).returncode  # noqa: S603

    assert [ignored(name) for name in LOOSE] == [0] * len(LOOSE)
    assert ignored("ops/backup-public.asc") == 1  # committed: the image imports it
    build = (ROOT / ".dockerignore").read_text().splitlines()
    assert {"**/*.asc", "!ops/backup-public.asc", "**/*.gpg", "**/*.bin", "**/*.dump"} <= set(build)


def test_the_guide_writes_no_key_or_dump_into_the_checkout():
    guide = (ROOT / "ops/gcp.md").read_text()
    written = re.findall(r'(?:>|gs://\S+" )"?(\S*(?:PRIVATE\.asc|dump\.gpg|dump\.bin))', guide)
    assert written
    assert all(path.startswith(("$K/", "$T/")) for path in written), written


def test_caddy_logs_no_query_no_referrer_and_no_link_token():
    """Its error log names the request of every 502: what was searched for went to gcplogs."""
    caddyfile = (OPS / "Caddyfile").read_text()
    assert re.search(r"^\s*request>headers>Referer delete$", caddyfile, re.MULTILINE)
    found = re.search(r"^\s*request>uri regexp (\S+) (\S+)$", caddyfile, re.MULTILINE)
    assert found, "nothing is cut from the logged address"
    pattern, replacement = found[1], found[2].replace("$", "\\")

    def logged(uri):
        return re.sub(pattern, replacement, uri)

    assert logged("/admin/contacts/contact/?q=904-555-0142") == "/admin/contacts/contact/"
    assert logged("/c/sEcReT-t0ken") == "/c/"
    assert logged("/c/sEcReT-t0ken?x=1") == "/c/"
    assert logged("/admin/") == "/admin/"
