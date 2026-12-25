"""A3: real worker processes: the defer helper, the periodic tasks and a killed worker."""

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import AlreadyEnqueued

from apps.core import jobs
from apps.core.models import ActivityEvent, Heartbeat
from apps.core.tasks import rescue_stalled
from apps.imports.models import ImportBatch

from . import tasks

pytestmark = pytest.mark.failure

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def start_worker(clean_queue, tmp_path):
    """Start `manage.py procrastinate worker` against the test database."""
    started = []

    def start(*args, **env):
        db = connection.settings_dict
        url = (
            f"postgresql://{quote(db['USER'])}:{quote(db['PASSWORD'], safe='')}"
            f"@{db['HOST']}:{db['PORT']}/{db['NAME']}"
        )
        log = (tmp_path / f"worker{len(started)}.log").open("w+")
        process = subprocess.Popen(  # noqa: S603
            [sys.executable, "manage.py", "procrastinate", "worker", *args],
            cwd=ROOT,
            env=os.environ
            | {"DJANGO_SETTINGS_MODULE": "tests.failure.settings", "DATABASE_URL": url}
            | env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        process.log = log
        started.append(process)
        return process

    yield start
    for process in started:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.log.close()


def output(process):
    process.log.seek(0)
    return process.log.read()


def wait_until(condition, process, seconds=45):
    deadline = time.monotonic() + seconds
    while not condition():
        assert process.poll() is None, output(process)
        assert time.monotonic() < deadline, output(process)
        time.sleep(0.2)


def test_a_rollback_in_a_real_worker_leaves_no_job(start_worker):
    jobs.defer(tasks.defer_and_commit)
    jobs.defer(tasks.defer_then_fail)
    jobs.defer(tasks.plain_defer_then_fail)
    worker = start_worker("--queues=tests", "--one-shot")
    assert worker.wait(timeout=45) == 0, output(worker)
    ran = dict(ProcrastinateJob.objects.values_list("task_name", "status"))
    assert ran["tests.worker.defer_then_fail"] == "failed"
    left = sorted(j.args["n"] for j in ProcrastinateJob.objects.filter(queue_name="never"))
    # 1 committed, 2 rolled back with its transaction, 3 is what a plain .defer() does in a
    # worker: the job survives the rollback, which is why jobs.defer exists.
    assert left == [1, 3]


def test_real_workers_write_both_heartbeats(start_worker, client):
    rt = start_worker("--name=rt", "--queues=alerts,default", "--concurrency=4")
    bulk = start_worker("--name=bulk", "--queues=bulk", "--concurrency=1")

    def ran(name):
        return ProcrastinateJob.objects.filter(task_name=name, status="succeeded").exists()

    wait_until(lambda: Heartbeat.objects.count() == 2, rt)
    wait_until(lambda: ran("core.rescue_stalled"), rt)
    assert client.get("/healthz").status_code == 200
    assert not ProcrastinateJob.objects.filter(status="failed").exists()
    for process in (rt, bulk):
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=45) == 0, output(process)


def test_a_killed_workers_job_runs_again(start_worker, run_jobs, settings):
    jobs.defer(tasks.hang_if_told)
    worker = start_worker("--queues=default", HANG="1")
    wait_until(lambda: ActivityEvent.objects.filter(verb="tests.ran").exists(), worker)
    worker.send_signal(signal.SIGKILL)
    worker.wait(timeout=10)
    job = ProcrastinateJob.objects.get(task_name="tests.worker.hang_if_told")
    assert job.status == "doing"  # nobody is left to finish it

    settings.STALLED_SECONDS = 2
    time.sleep(2.5)
    with contextlib.suppress(AlreadyEnqueued):  # the dead worker may have queued one itself
        jobs.defer(rescue_stalled, timestamp=0)
    run_jobs()

    job.refresh_from_db()
    assert job.status == "succeeded"
    pids = [e.data["pid"] for e in ActivityEvent.objects.filter(verb="tests.ran")]
    assert sorted(pids) == sorted([worker.pid, os.getpid()])


def test_a_real_worker_reads_the_file_the_web_saved(start_worker, client, sign_in, settings):
    sign_in("Manager")
    name = "calls_cp1252.csv"
    data = (ROOT / "tests" / "db" / "fixtures" / "imports" / name).read_bytes()
    file = SimpleUploadedFile(name, data)
    client.post("/admin/imports/importbatch/add/", {"file": file, "source": "towbook"})
    batch = ImportBatch.objects.get()

    worker = start_worker(
        "--queues=default", "--one-shot", TEST_MEDIA_ROOT=str(settings.MEDIA_ROOT)
    )
    assert worker.wait(timeout=45) == 0, output(worker)
    batch.refresh_from_db()
    assert (batch.status, batch.error) == ("uploaded", "")
    assert batch.mapping_used == {"sheet": 0, "header_row": 4}
