"""S6: the policy follows the path."""

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.test import RequestFactory

from apps.core import csp


def respond(path, **headers):
    middleware = csp.CSPMiddleware(lambda request: HttpResponse(headers=headers))
    return middleware(RequestFactory().get(path)).headers["Content-Security-Policy"]


@pytest.mark.parametrize("path", ["/", "/healthz/web", "/portal/flows/1/edit", "/c/token"])
def test_everything_outside_the_admin_is_strict(path):
    policy = respond(path)
    assert policy == csp.STRICT
    assert "unsafe" not in policy


def test_admin_pages_may_evaluate_but_not_run_inline_scripts():
    policy = respond("/admin/login/")
    assert policy == csp.ADMIN
    assert "script-src 'self' 'unsafe-eval';" in policy


def test_a_view_can_set_its_own_policy():
    own = "default-src 'none'; frame-ancestors 'self'"
    assert respond("/chat/frame", **{"Content-Security-Policy": own}) == own


def test_the_middleware_is_on():
    assert "apps.core.csp.CSPMiddleware" in settings.MIDDLEWARE
