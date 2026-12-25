"""Shared fixtures: an empty job queue, and running the jobs a test deferred."""

from unittest import mock

import pytest
from django.db import connection
from procrastinate.contrib.django import app


# A flush skips Procrastinate's tables and drops rows that migrations seeded, hence both.
@pytest.fixture
def clean_queue(transactional_db, django_db_serialized_rollback):
    with connection.cursor() as cursor:
        cursor.execute(
            "TRUNCATE procrastinate_jobs, procrastinate_events,"
            " procrastinate_periodic_defers, procrastinate_workers RESTART IDENTITY CASCADE"
        )


@pytest.fixture
def run_jobs(clean_queue):
    """Call it to run every job that is due, as a worker would, then return.

    Periodic tasks are cleared so that sweeps and heartbeats stay out of tests.
    """

    def run():
        with (
            mock.patch.dict(app.periodic_registry.periodic_tasks, clear=True),
            app.replace_connector(app.connector.get_worker_connector()) as worker_app,
        ):
            worker_app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)

    return run
