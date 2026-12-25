"""Housekeeping jobs: a heartbeat per queue, a dead worker's jobs given back, the nightly dump."""

import logging
import urllib.request

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.utils import timezone
from procrastinate.contrib.django import app

from .models import Heartbeat

logger = logging.getLogger(__name__)


def _beat(name):
    Heartbeat.objects.update_or_create(name=name, defaults={"at": timezone.now()})
    if settings.HEARTBEAT_URL:
        try:
            # The address comes from our own environment, never from a request.
            urllib.request.urlopen(settings.HEARTBEAT_URL, timeout=5).close()  # noqa: S310
        except (OSError, ValueError):
            logger.warning("heartbeat: HEARTBEAT_URL did not answer")  # the URL may hold a token


@app.periodic(cron="*/1 * * * *")
@app.task(name="core.heartbeat_rt", queue="default", queueing_lock="heartbeat_rt")
def heartbeat_rt(timestamp: int):
    _beat("rt")


# Ahead of everything else in its queue, so that a campaign cannot starve it.
@app.periodic(cron="*/1 * * * *")
@app.task(name="core.heartbeat_bulk", queue="bulk", priority=100, queueing_lock="heartbeat_bulk")
def heartbeat_bulk(timestamp: int):
    _beat("bulk")


@app.periodic(cron="*/1 * * * *")
@app.task(name="core.rescue_stalled", queueing_lock="rescue", pass_context=True)
async def rescue_stalled(context, timestamp: int):
    """Put back the jobs of a worker that died. Safe only because every task may run twice."""
    manager = context.app.job_manager
    for job in await manager.get_stalled_jobs(seconds_since_heartbeat=settings.STALLED_SECONDS):
        await manager.retry_job(job)


@app.periodic(cron="0 7 * * *")  # 02:00 or 03:00 in Jacksonville: the business is closed
@app.task(name="core.backup", queueing_lock="backup")
def backup(timestamp: int):
    """The nightly dump, encrypted to the owner's public key, into DUMP_BUCKET (platform.md 8)."""
    if not settings.DUMP_BUCKET:
        return  # a laptop or a drill: there is nowhere to put it
    if not settings.DBBACKUP_GPG_RECIPIENT:
        raise ImproperlyConfigured("BACKUP_GPG_RECIPIENT is not set: no dump is stored unencrypted")
    call_command("dbbackup", "--encrypt", "--noinput")
