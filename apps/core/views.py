import logging
import shutil
from datetime import timedelta

from django.conf import settings
from django.db import Error, connection
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import Heartbeat

logger = logging.getLogger(__name__)

HEARTBEAT_MAX_AGE = timedelta(seconds=180)
ARCHIVE_MAX_AGE = timedelta(minutes=20)
BASE_BACKUP_MAX_AGE = timedelta(hours=26)
DISK_MAX_USED = 0.85


def _plain(ok):
    """Health responses say only ok or fail (platform.md section 9)."""
    return HttpResponse(
        "ok" if ok else "fail", status=200 if ok else 503, content_type="text/plain"
    )


@require_safe
@never_cache
def healthz_web(request):
    """Can the web process reach the database?"""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Error:
        logger.exception("healthz: database unreachable")
        return _plain(False)
    return _plain(True)


@require_safe
@never_cache
def healthz(request):
    """The database, and both workers: each has written a heartbeat in the last three minutes."""
    try:
        fresh = Heartbeat.objects.filter(
            name__in=("rt", "bulk"), at__gte=timezone.now() - HEARTBEAT_MAX_AGE
        ).count()
    except Error:
        logger.exception("healthz: database unreachable")
        return _plain(False)
    return _plain(fresh == 2)


def archiver():
    """When PostgreSQL last archived a WAL file, and when it last failed to."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT last_archived_time, last_failed_time FROM pg_stat_archiver")
        return cursor.fetchone()


def backup_problems():
    """Why the backups cannot be relied on now (platform.md section 9); empty when they can."""
    now = timezone.now()
    archived, failed = archiver()
    if failed and (not archived or failed > archived):
        yield "the last attempt to archive WAL failed"
    if not archived or archived < now - ARCHIVE_MAX_AGE:
        yield "no WAL archived in 20 minutes"
    if not Heartbeat.objects.filter(name="basebackup", at__gte=now - BASE_BACKUP_MAX_AGE).exists():
        yield "no base backup in 26 hours"
    disk = shutil.disk_usage(settings.BASE_DIR)  # in a container, the machine's disk
    if disk.used / (disk.used + disk.free) > DISK_MAX_USED:
        yield "the disk is over 85% full"


@require_safe
@never_cache
def healthz_backup(request):
    """Fails unless the server says it takes backups (BACKUP_CHECK=1) and they are in order."""
    if not settings.BACKUP_CHECK:
        return _plain(False)
    try:
        problems = list(backup_problems())
    except (Error, OSError):
        logger.exception("healthz/backup: could not be checked")
        return _plain(False)
    if problems:
        logger.warning("healthz/backup: %s", "; ".join(problems))
    return _plain(not problems)
