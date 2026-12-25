"""S3: the job harness."""

from unittest import mock

import pytest
from django.db import transaction
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

ran = []


@app.task(name="tests.record")
def record(value):
    ran.append(value)


@pytest.fixture(autouse=True)
def _forget():
    ran.clear()


def test_run_jobs_runs_what_was_deferred(run_jobs):
    record.defer(value=1)
    run_jobs()
    assert ran == [1]
    assert ProcrastinateJob.objects.get().status == "succeeded"


def test_a_job_deferred_in_a_rolled_back_transaction_is_gone(run_jobs):
    def defer_then_fail():
        with transaction.atomic():
            record.defer(value=2)
            raise RuntimeError("roll back")

    with pytest.raises(RuntimeError):
        defer_then_fail()
    run_jobs()
    assert ran == []
    assert not ProcrastinateJob.objects.exists()


def test_periodic_tasks_stay_out_of_run_jobs(run_jobs):
    with (
        mock.patch.dict(app.tasks),
        mock.patch.dict(app.periodic_registry.periodic_tasks),
    ):
        app.periodic(cron="* * * * *")(app.task(name="tests.tick")(lambda timestamp: None))
        run_jobs()
    assert not ProcrastinateJob.objects.filter(task_name="tests.tick").exists()


def test_the_queue_is_empty_for_each_test(clean_queue):
    assert not ProcrastinateJob.objects.exists()
