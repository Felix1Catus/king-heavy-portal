"""Tasks for the worker processes of test_worker.py."""

import os
import time

from django.db import transaction
from procrastinate.contrib.django import app

from apps.core import jobs
from apps.core.models import ActivityEvent
from apps.messaging import marketing


@app.task(name="tests.worker.hang_if_told")
def hang_if_told():
    ActivityEvent.objects.create(verb="tests.ran", data={"pid": os.getpid()})
    if os.environ.get("HANG"):
        time.sleep(600)


@app.task(name="tests.worker.noop", queue="never")
def noop(n):
    pass


@app.task(name="tests.worker.defer_and_commit", queue="tests")
def defer_and_commit():
    with transaction.atomic():
        jobs.defer(noop, n=1)


@app.task(name="tests.worker.defer_then_fail", queue="tests")
def defer_then_fail():
    with transaction.atomic():
        jobs.defer(noop, n=2)
        raise RuntimeError("roll back")


@app.task(name="tests.worker.plain_defer_then_fail", queue="tests")
def plain_defer_then_fail():
    with transaction.atomic():
        noop.defer(n=3)
        raise RuntimeError("roll back")


# The worker reads the real clock; a campaign test must not depend on the time of day.
if os.environ.get("OFFER_HOURS_OPEN"):
    marketing.next_allowed = lambda channel, address, site, now: now
