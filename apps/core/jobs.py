"""Deferring jobs and retrying them (backend.md section 8). Every defer goes through here.

Job arguments are record ids only: procrastinate writes them into its log lines.
"""

from django.db import connection, transaction
from procrastinate import BaseRetryStrategy, RetryDecision
from procrastinate.contrib.django import app
from procrastinate.contrib.django.django_connector import DjangoConnector


def defer(task, *, opts=None, **kwargs):
    """Defer `task` inside Django's current transaction, so job and rows commit or vanish together.

    A plain `.defer()` does that only in web processes. A worker's connector has its own pool, so
    there the job could run before its row commits, or outlive a rollback; hand it our connection.
    `opts` are `task.configure` options (schedule_at, lock, queueing_lock, ...).
    """
    options = dict(opts or {})
    # The savepoint keeps an AlreadyEnqueued from poisoning the caller's transaction.
    with transaction.atomic():
        if not isinstance(app.connector, DjangoConnector):
            connection.ensure_connection()
            options["connection"] = connection.connection
        return task.configure(**options).defer(**kwargs)


class Transient(Exception):
    """A failure worth trying again."""


class Ladder(BaseRetryStrategy):
    """Retry a Transient failure after 1, 5, 30 and 120 minutes, then give up."""

    DELAYS = (60, 300, 1800, 7200)

    def get_retry_decision(self, *, exception, job):
        if not isinstance(exception, Transient) or job.attempts >= len(self.DELAYS):
            return None
        return RetryDecision(retry_in={"seconds": self.DELAYS[job.attempts]})
