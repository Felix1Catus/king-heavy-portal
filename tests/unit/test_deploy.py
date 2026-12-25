"""A10: deploy.sh, install.sh and the deploy workflow's own shell, against stand-ins for docker,
gcloud and gh. No server, no registry, no cloud.
"""

import re
import shutil
import textwrap
from pathlib import Path

import pytest

from tests.unit.stubs import Stubs

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "ops"
WORKFLOW = (ROOT / ".github/workflows/deploy.yml").read_text()

# The server's docker. BROKEN and BADMIGRATION name a tag that fails; CRASHED a worker that does.
DOCKER = """
tag=$(sed -n 's/^TAG=//p' release.env 2>/dev/null || true)
case "$*" in
  *" ps -q "*) echo "id-${!#}" ;;
  inspect*) case "${!#}" in "id-${CRASHED:-none}") echo "true 4" ;; *) echo "true 0" ;; esac ;;
  *"--wait-timeout"*) echo "up with TAG=$tag" >>"$STUB_LOG"; [ "$tag" != "${BROKEN:-none}" ] ;;
  *"manage.py migrate"*) [ "$tag" != "${BADMIGRATION:-none}" ] ;;
  *" up -d") echo "up with TAG=$tag" >>"$STUB_LOG"; [ -z "${DOCKER_DOWN:-}" ] ;;
  stats*) echo "portal-web-1 120MiB / 1.9GiB" ;;
esac
"""


@pytest.fixture
def stubs(tmp_path):
    stubs = Stubs(tmp_path)
    stubs.add("docker", DOCKER)
    stubs.add("sleep")
    return stubs


@pytest.fixture
def server(tmp_path, stubs):
    """/opt/portal with the server's own settings files."""
    directory = tmp_path / "opt-portal"
    directory.mkdir()
    (directory / ".env").write_text("BACKUP_BUCKET=server-bucket\n")
    (directory / "app.env").write_text("PROVIDER_SMS=fake\n")
    stubs.env["PORTAL_DIR"] = str(directory)
    return directory


def released(server, tag, backup_sh="exit 0"):
    """A server running `tag`, with the backup.sh that release left there."""
    (server / "release.env").write_text(f"TAG={tag}\n")
    script = server / "backup.sh"
    script.write_text(f'#!/usr/bin/env bash\necho "backup.sh" >>"$STUB_LOG"\n{backup_sh}\n')
    script.chmod(0o755)


def deploy(stubs, tag="new", **env):
    return stubs.run(OPS / "deploy.sh", tag, **env)


def docker_calls(stubs):
    """Compose calls without the file arguments every one of them carries."""
    prefix = "docker compose -f compose.yaml -f compose.prod.yaml --env-file .env --env-file "
    return [call.replace(f"{prefix}release.env ", "dc ") for call in stubs.calls]


def test_a_first_release(stubs, server):
    run = deploy(stubs)
    assert run.returncode == 0, run.stderr
    assert (server / "release.env").read_text() == "TAG=new\n"
    calls = docker_calls(stubs)
    order = [
        "dc pull web db",
        "dc up -d --wait db",
        "dc run --rm -T web python manage.py migrate --noinput",
        "dc run --rm -T web python manage.py createcachetable",
        "dc up -d --wait --wait-timeout 180",
        "dc exec -T caddy caddy reload --config /etc/caddy/Caddyfile",
    ]
    assert [calls.index(call) for call in order] == sorted(calls.index(call) for call in order)
    assert not any("stop worker" in call for call in calls)
    assert "release new" in (server / "memory.log").read_text()
    assert "portal-web-1 120MiB" in (server / "memory.log").read_text()


def test_a_later_release_stops_the_workers_while_it_migrates(stubs, server):
    released(server, "old")
    run = deploy(stubs)
    assert run.returncode == 0, run.stderr
    calls = docker_calls(stubs)
    stop = calls.index("dc stop worker worker-bulk")
    assert stop < calls.index("dc run --rm -T web python manage.py migrate --noinput")


@pytest.mark.parametrize(
    "trouble", [{"BROKEN": "new"}, {"BADMIGRATION": "new"}, {"CRASHED": "worker-bulk"}]
)
def test_a_release_that_does_not_come_up_puts_the_old_tag_back(stubs, server, trouble):
    released(server, "old")
    run = deploy(stubs, **trouble)
    assert run.returncode != 0
    assert (server / "release.env").read_text() == "TAG=old\n"
    assert "going back to old" in run.stderr
    assert stubs.calls[-1] == "up with TAG=old"
    assert stubs.calls.count("up with TAG=old") == 1
    assert not any("caddy reload" in call or "prune" in call for call in stubs.calls)


def test_a_rollback_that_fails_too_ends(stubs, server):
    released(server, "old")
    run = deploy(stubs, BROKEN="new", DOCKER_DOWN="1")
    assert run.returncode != 0
    assert stubs.calls.count("up with TAG=old") == 1


def test_a_first_release_that_fails_is_not_kept_as_a_release(stubs, server):
    run = deploy(stubs, BROKEN="new")
    assert run.returncode != 0
    assert not (server / "release.env").exists()


def test_a_later_release_takes_a_base_backup_before_anything_else(stubs, server):
    released(server, "old")
    assert deploy(stubs).returncode == 0
    assert stubs.calls[0] == "backup.sh"


@pytest.mark.parametrize("how", ["missing", "not executable", "failing"])
def test_without_a_backup_nothing_is_released(stubs, server, how):
    released(server, "old", backup_sh="exit 1" if how == "failing" else "exit 0")
    if how == "missing":
        (server / "backup.sh").unlink()
    if how == "not executable":
        (server / "backup.sh").chmod(0o644)
    assert deploy(stubs).returncode != 0
    assert (server / "release.env").read_text() == "TAG=old\n"
    assert not [call for call in stubs.calls if call.startswith("docker")]


def checkout(tmp_path):
    """The ops folder as the workflow copies it to /tmp/ops."""
    return Path(shutil.copytree(OPS, tmp_path / "tmp-ops"))


@pytest.fixture
def systemd(tmp_path, stubs):
    """Where install.sh puts the timer, and a systemctl that only records."""
    units = tmp_path / "units"
    units.mkdir()
    stubs.env["UNIT_DIR"] = str(units)
    stubs.add("systemctl")
    return units


def test_install_copies_the_release_and_keeps_the_servers_own_files(
    stubs, server, tmp_path, systemd
):
    source = checkout(tmp_path)
    released(server, "old")
    # The release installs its own backup.sh; the one there before is the running release's.
    (source / "backup.sh").write_text('#!/usr/bin/env bash\necho "new backup.sh" >>"$STUB_LOG"\n')
    (source / ".env").write_text("BACKUP_BUCKET=laptop\n")
    (source / "app.env").write_text("PROVIDER_SMS=live\n")
    (source / "release.env").write_text("TAG=laptop\n")
    (server / "Caddyfile").write_text("old\n")
    inode = (server / "Caddyfile").stat().st_ino
    (source / "Caddyfile").write_text("changed for this release\n")

    run = stubs.run(source / "install.sh", "new")

    assert run.returncode == 0, run.stderr
    assert (server / "Caddyfile").read_text() == "changed for this release\n"
    assert (server / "Caddyfile").stat().st_ino == inode  # Caddy mounts the file itself
    assert (server / "db/init/10-app.sh").exists()
    assert (server / ".env").read_text() == "BACKUP_BUCKET=server-bucket\n"
    assert (server / "app.env").read_text() == "PROVIDER_SMS=fake\n"
    assert (server / "release.env").read_text() == "TAG=new\n"
    for script in ("deploy.sh", "install.sh", "backup.sh"):
        assert (server / script).stat().st_mode & 0o111
    assert "new backup.sh" in stubs.calls
    assert sorted(unit.name for unit in systemd.iterdir()) == [
        "portal-backup.service",
        "portal-backup.timer",
    ]
    assert stubs.calls[-2:] == [
        "systemctl daemon-reload",
        "systemctl enable --now portal-backup.timer",
    ]

    (source / "Caddyfile").write_text("changed again\n")  # a second release
    assert stubs.run(source / "install.sh", "newer").returncode == 0
    assert (server / "Caddyfile").read_text() == "changed again\n"


# The workflow


BLOCK = r"((?:(?: {10,}[^\n]*)?\n)+)"  # the indented lines after `run: |`


def step(name):
    """The shell of the workflow step called `name`."""
    found = re.search(rf"- name: {re.escape(name)}\n(?:[^\n]*\n)*?[ ]+run: \|\n{BLOCK}", WORKFLOW)
    return textwrap.dedent(found[1])


def run_step(stubs, tmp_path, name, **env):
    script = tmp_path / "step.sh"
    script.write_text(step(name))
    return stubs.run(script, interpreter=("bash", "-e"), cwd=ROOT, **env)


VARIABLES = {
    "GCP_PROJECT": "a-project",
    "GCP_WORKLOAD_IDENTITY_PROVIDER": "projects/1/locations/global/x",
    "GCP_DEPLOY_SERVICE_ACCOUNT": "deploy@a-project.example.com",
    "PORTAL_HOST": "portal.example.com",
}


def test_the_workflow_runs_only_by_hand():
    triggers = re.search(r"^on:\n((?:(?: .*)?\n)+)", WORKFLOW, re.M)[1]
    assert re.findall(r"^  (\S+):", triggers, re.M) == ["workflow_dispatch"]


def test_no_expression_is_pasted_into_a_shell():
    """A value in ${{ }} inside `run` is read as shell; variables are passed through env."""
    scripts = re.findall(rf"run: \|\n{BLOCK}", WORKFLOW) + re.findall(r"run: (?!\|)(.*)", WORKFLOW)
    assert len(scripts) == 5
    assert not [script for script in scripts if "${{" in script]


@pytest.mark.parametrize("missing", [list(VARIABLES), ["PORTAL_HOST"]], ids=["all", "one"])
def test_without_the_repository_variables_it_stops_first(stubs, tmp_path, missing):
    first = re.search(r"steps:\n      - (?:name|uses): (.*)", WORKFLOW)[1]
    assert first == "Stop here unless the repository variables are set"
    env = {**VARIABLES, **dict.fromkeys(missing, "")}
    run = run_step(stubs, tmp_path, first, **env)
    assert run.returncode == 1
    assert "Nothing was deployed" in run.stdout
    assert all(name in run.stdout for name in missing)
    assert stubs.calls == []


def test_with_the_variables_it_goes_on(stubs, tmp_path):
    name = "Stop here unless the repository variables are set"
    assert run_step(stubs, tmp_path, name, **VARIABLES).returncode == 0


@pytest.mark.parametrize(("green_runs", "code"), [("0", 1), ("1", 0)], ids=["red", "green"])
def test_only_a_commit_that_passed_ci_is_released(stubs, tmp_path, green_runs, code):
    stubs.add("git", "echo abc123")
    stubs.add("gh", f"echo {green_runs}")
    github_env = tmp_path / "github-env"
    github_env.touch()
    run = run_step(
        stubs, tmp_path, "Require a green CI run for this commit", GITHUB_ENV=str(github_env)
    )
    assert run.returncode == code
    assert github_env.read_text() == ("SHA=abc123\n" if code == 0 else "")
    assert "gh run list --workflow ci.yml --commit abc123 --status success" in " ".join(stubs.calls)


@pytest.mark.parametrize("in_registry", [False, True])
def test_the_images_are_built_when_the_registry_has_none(stubs, tmp_path, in_registry):
    stubs.add("gcloud")
    stubs.add("docker", "" if in_registry else 'case "$1" in manifest) exit 1 ;; esac')
    name = "Build and push the images the registry does not have yet"
    run = run_step(stubs, tmp_path, name, SHA="abc123", **VARIABLES)
    assert run.returncode == 0, run.stderr
    image = "us-east1-docker.pkg.dev/a-project/portal"
    db_tag = re.search(r"/(db:\S+)", (OPS / "compose.yaml").read_text())[1]
    pushed = [call.split()[-1] for call in stubs.calls if call.startswith("docker push ")]
    assert pushed == ([] if in_registry else [f"{image}/web:abc123", f"{image}/{db_tag}"])


def test_ops_goes_to_the_server_into_an_empty_folder_and_installs_that_commit(stubs, tmp_path):
    stubs.add("gcloud")
    run = run_step(stubs, tmp_path, "Copy ops/ to the server and install", SHA="abc123", ZONE="z")
    assert run.returncode == 0, run.stderr
    removed, copied, installed = stubs.calls
    assert removed.startswith("gcloud compute ssh ")
    assert "--command sudo rm -rf /tmp/ops " in removed
    assert copied.startswith("gcloud compute scp --recurse ops portal-vm:/tmp/ops ")
    assert "--command sudo /tmp/ops/install.sh abc123 " in installed
    assert all("--tunnel-through-iap" in call for call in stubs.calls)


def test_the_database_server_logs_no_row_values():
    """Its log goes to gcplogs too: DETAIL and STATEMENT lines quote numbers and addresses."""
    compose = (OPS / "compose.yaml").read_text()
    assert "- log_error_verbosity=terse\n" in compose
    assert "- log_min_error_statement=panic\n" in compose
