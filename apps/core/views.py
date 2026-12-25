import logging

from django.db import Error, connection
from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

logger = logging.getLogger(__name__)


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
