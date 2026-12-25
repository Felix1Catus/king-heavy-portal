"""A11: backup.sh against a stand-in docker, and the timer that runs it. No bucket, no cloud."""

from pathlib import Path

import pytest

from tests.unit.stubs import Stubs

OPS = Path(__file__).resolve().parents[2] / "ops"
BUCKET = "gs://the-bucket/pg"
CLOUD = "--cloud-provider google-cloud-storage"
EXEC = "docker compose -f compose.yaml -f compose.prod.yaml --env-file .env --env-file release.env"


@pytest.fixture
def stubs(tmp_path):
    stubs = Stubs(tmp_path)
    stubs.add("docker", 'case "$*" in *"${FAILS:-nothing}"*) exit 1 ;; esac')
    stubs.env["PORTAL_DIR"] = str(tmp_path)
    return stubs


def run(stubs, tmp_path, env_file="BACKUP_BUCKET=the-bucket\n", **env):
    (tmp_path / ".env").write_text(env_file)
    return stubs.run(OPS / "backup.sh", **env)


def calls(stubs):
    return [call.removeprefix(f"{EXEC} ") for call in stubs.calls]


@pytest.mark.parametrize("server", ["portal", "portal2"])
def test_backup_then_prune_then_say_so(stubs, tmp_path, server):
    env_file = "BACKUP_BUCKET=the-bucket\n"
    if server != "portal":  # set after a rebuild, so the old server's backups stay apart
        env_file += f"BACKUP_SERVER={server}\n"
    result = run(stubs, tmp_path, env_file)
    assert result.returncode == 0, result.stderr
    in_db = "exec -T -u postgres db"
    assert calls(stubs) == [
        f"{in_db} barman-cloud-backup {CLOUD} --gzip --immediate-checkpoint {BUCKET} {server}",
        f"{in_db} barman-cloud-backup-delete {CLOUD} -r RECOVERY WINDOW OF 30 DAYS {BUCKET}"
        f" {server}",
        "run --rm --no-deps -T web python manage.py heartbeat basebackup",
    ]


@pytest.mark.parametrize("fails", ["barman-cloud-backup ", "barman-cloud-backup-delete"])
def test_a_step_that_fails_leaves_no_heartbeat(stubs, tmp_path, fails):
    result = run(stubs, tmp_path, FAILS=fails)
    assert result.returncode != 0
    assert not [call for call in calls(stubs) if "heartbeat" in call]


@pytest.mark.parametrize("env_file", ["", "BACKUP_BUCKET=\n"])
def test_without_a_bucket_nothing_runs(stubs, tmp_path, env_file):
    result = run(stubs, tmp_path, env_file)
    assert result.returncode != 0
    assert "BACKUP_BUCKET is not set" in result.stderr
    assert not stubs.calls


def test_the_timer_runs_it_daily_at_0330_jacksonville_time():
    timer = (OPS / "systemd/portal-backup.timer").read_text().splitlines()
    assert "OnCalendar=*-*-* 03:30 America/New_York" in timer
    assert "Persistent=true" in timer  # a run missed while the machine was off is made up
    service = (OPS / "systemd/portal-backup.service").read_text().splitlines()
    assert "ExecStart=/opt/portal/backup.sh" in service
    assert "Type=oneshot" in service
