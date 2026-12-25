"""A3: the defer helper, the retry ladder and the periodic tasks."""

import inspect
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from django.db import connection, transaction
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import AlreadyEnqueued

from apps.core import jobs, tasks
from apps.core.models import Heartbeat


@app.task(name="tests.noop")
def noop(n):
    pass


@app.task(name="tests.flaky", retry=jobs.Ladder())
def flaky(kind):
    raise {"transient": jobs.Transient, "bug": ValueError}[kind]()


@app.task(name="tests.defer_then_fail_inside_a_task")
def defer_then_fail():
    with transaction.atomic():
        jobs.defer(noop, n=2)
        raise RuntimeError("roll back")


@app.task(name="tests.defer_and_commit_inside_a_task")
def defer_and_commit():
    with transaction.atomic():
        jobs.defer(noop, n=1)


def deferred():
    return sorted(job.args["n"] for job in ProcrastinateJob.objects.filter(task_name="tests.noop"))


def test_a_rollback_inside_a_task_run_by_run_jobs_leaves_no_job(run_jobs):
    jobs.defer(defer_and_commit)
    jobs.defer(defer_then_fail)
    run_jobs()
    assert deferred() == [1]
    statuses = dict(ProcrastinateJob.objects.values_list("task_name", "status"))
    assert statuses["tests.defer_then_fail_inside_a_task"] == "failed"


def test_a_rollback_in_a_web_process_leaves_no_job(clean_queue):
    def defer_then_raise():
        with transaction.atomic():
            jobs.defer(noop, n=3)
            raise RuntimeError("roll back")

    with pytest.raises(RuntimeError):
        defer_then_raise()
    assert deferred() == []


def test_options_reach_the_job(clean_queue):
    later = timezone.now() + timedelta(hours=1)
    jobs.defer(noop, opts={"schedule_at": later, "queue": "bulk", "lock": "one"}, n=4)
    job = ProcrastinateJob.objects.get()
    assert (job.scheduled_at, job.queue_name, job.lock) == (later, "bulk", "one")


def test_a_second_queueing_lock_leaves_the_transaction_usable(clean_queue):
    with transaction.atomic():
        jobs.defer(noop, opts={"queueing_lock": "only"}, n=5)
        with pytest.raises(AlreadyEnqueued):
            jobs.defer(noop, opts={"queueing_lock": "only"}, n=6)
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")  # fails if the transaction had been aborted
    assert deferred() == [5]


def make_due():
    with connection.cursor() as cursor:
        cursor.execute("UPDATE procrastinate_jobs SET scheduled_at = now()")


def test_transient_failures_climb_the_ladder_then_stop(run_jobs):
    jobs.defer(flaky, kind="transient")
    for seconds in (60, 300, 1800, 7200):
        before = timezone.now()
        run_jobs()
        after = timezone.now()
        job = ProcrastinateJob.objects.get()
        assert job.status == "todo"
        wait = timedelta(seconds=seconds)
        assert before + wait <= job.scheduled_at <= after + wait
        make_due()
    run_jobs()
    job = ProcrastinateJob.objects.get()
    assert (job.status, job.attempts) == ("failed", 5)  # the first try and four retries


def test_other_failures_are_not_retried(run_jobs):
    jobs.defer(flaky, kind="bug")
    run_jobs()
    job = ProcrastinateJob.objects.get()
    assert (job.status, job.attempts) == ("failed", 1)


def test_every_periodic_task_takes_a_timestamp():
    periodic = {p.task.name: p.task for p in app.periodic_registry.periodic_tasks.values()}
    assert set(periodic) >= {"core.heartbeat_rt", "core.heartbeat_bulk", "core.rescue_stalled"}
    for task in periodic.values():
        assert "timestamp" in inspect.signature(task.func).parameters, task.name
    assert tasks.heartbeat_bulk.priority == 100
    assert tasks.heartbeat_bulk.queue == "bulk"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("ages", "status"),
    [
        ({"rt": 0, "bulk": 0}, 200),
        ({"rt": 170, "bulk": 170}, 200),
        ({"rt": 181, "bulk": 0}, 503),
        ({"rt": 0, "bulk": 181}, 503),
        ({"rt": 0}, 503),  # one worker never started
        ({}, 503),
    ],
)
def test_healthz_needs_both_workers(client, ages, status):
    for name, age in ages.items():
        Heartbeat.objects.create(name=name, at=timezone.now() - timedelta(seconds=age))
    response = client.get("/healthz")
    assert response.status_code == status
    assert response.content == (b"ok" if status == 200 else b"fail")


@pytest.fixture
def monitor():
    """A local stand-in for the outside monitor behind HEARTBEAT_URL."""
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/ping", hits
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.mark.django_db
def test_a_heartbeat_writes_its_row_and_tells_the_monitor(monitor, settings):
    settings.HEARTBEAT_URL, hits = monitor
    tasks.heartbeat_rt(timestamp=0)
    assert Heartbeat.objects.get().name == "rt"
    assert hits == ["/ping"]


@pytest.mark.django_db
def test_a_dead_monitor_does_not_stop_the_heartbeat(settings):
    settings.HEARTBEAT_URL = "http://127.0.0.1:1/ping"  # nothing listens there
    tasks.heartbeat_bulk(timestamp=0)
    assert Heartbeat.objects.get().name == "bulk"
