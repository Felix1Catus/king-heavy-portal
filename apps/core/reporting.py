"""What error reports may show, and how they are mailed (platform.md section 9)."""

import asyncio
import re
import threading

from django.db import connections
from django.utils.log import AdminEmailHandler
from django.views.debug import SafeExceptionReporterFilter


class MaskPost(SafeExceptionReporterFilter):
    """Reports name the fields posted and the cookies sent, never what was in them."""

    # Django's list, and: every cookie (META has the CSRF one) and the ping URL, which may hold a
    # token.
    hidden_settings = re.compile(
        "API|AUTH|TOKEN|KEY|SECRET|PASS|SIGNATURE|COOKIE|HEARTBEAT_URL", re.IGNORECASE
    )

    def get_post_parameters(self, request):
        if request is None:
            return {}
        masked = request.POST.copy()
        for name in masked:
            masked[name] = self.cleansed_substitute
        return masked

    def get_safe_cookies(self, request):
        return dict.fromkeys(getattr(request, "COOKIES", {}), self.cleansed_substitute)


class ErrorMail(AdminEmailHandler):
    """Django's mail to ADMINS, safe to use from anywhere.

    A worker logs a failed job from its event loop, where the database (the test list, the saved
    key) may not be used; and trouble while mailing must not break the code that logged.
    """

    def emit(self, record):
        # A health check answering "fail" is logged by Django as an error on every probe. The
        # uptime check raises that alarm itself; a 500 from the same address is still mailed.
        request = getattr(record, "request", None)
        if getattr(record, "status_code", None) == 503 and request.path.startswith("/healthz"):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self._mail(record)
        else:
            # Not joined: the handler's lock is held here, and the loop has other work.
            threading.Thread(target=self._mail_in_thread, args=(record,), name="error-mail").start()

    def _mail(self, record):
        try:
            super().emit(record)
        except Exception:
            self.handleError(record)

    def _mail_in_thread(self, record):
        try:
            self._mail(record)
        finally:
            connections.close_all()
