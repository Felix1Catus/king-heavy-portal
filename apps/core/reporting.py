"""What logs and error reports may show, and how they are mailed (platform.md section 9)."""

import asyncio
import logging
import re
import threading

from django.db import connections
from django.utils.log import AdminEmailHandler
from django.views.debug import ExceptionReporter, SafeExceptionReporterFilter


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


class Report(ExceptionReporter):
    """Reports without what was searched for or uploaded: a name, number or address."""

    def get_traceback_data(self):
        data = super().get_traceback_data()
        if self.request is None:
            return data
        masked = self.filter.cleansed_substitute
        data["request_GET_items"] = [(name, masked) for name in self.request.GET]
        data["request_FILES_items"] = [(name, masked) for name in self.request.FILES]
        data["request_insecure_uri"] = data["request_insecure_uri"].partition("?")[0]
        for name in ("QUERY_STRING", "RAW_URI", "HTTP_REFERER"):
            if data["request_meta"].get(name):
                data["request_meta"][name] = masked
        return data


class NoRowValues(logging.Filter):
    """Cuts what PostgreSQL quotes from a row off every error that is logged or mailed.

    "DETAIL:  Key (kind, value)=(phone, +19045550100) already exists." would put numbers and
    addresses into the log and the error mail.
    """

    def filter(self, record):
        waiting, seen = [record.exc_info[1]] if record.exc_info else [], set()
        while waiting:
            error = waiting.pop()
            if error is None or error in seen:
                continue
            seen.add(error)
            error.args = tuple(
                arg.partition("\nDETAIL:")[0] if isinstance(arg, str) else arg for arg in error.args
            )
            waiting += [error.__cause__, error.__context__, *getattr(error, "exceptions", ())]
        return True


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
