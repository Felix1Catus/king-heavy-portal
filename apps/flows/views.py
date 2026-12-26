"""The flow editor's pages and JSON (chat.md sections 7 and 9). Admins and Managers only.

A JSON endpoint answers 401 or 403, never a redirect to the sign-in page. Every POST needs the
CSRF token, in the X-CSRFToken header or, in the test chat, the form field.
"""

import json
import logging
from functools import wraps

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from apps.chat import views as chat
from apps.chat.service import catalog
from apps.core import csp
from apps.core.models import SiteSettings
from chatengine import edits, engine
from chatengine.check import ERROR, check
from chatengine.graph import load_graph

from . import panel, service, testchat
from .models import Flow, FlowEdit, FlowVersion

log = logging.getLogger(__name__)

CHANGED_BY_OTHER = "{} changed the chart. Your last change was not saved."
CHANGED_ELSEWHERE = "The chart was changed in another window. Your last change was not saved."
TEST_CHANGED = "The chart changed, so restart the test."
TEST_BROKEN = "The test chat cannot run this chart yet. Fix the problems listed, then restart."


def _may_edit(user):
    return user.is_staff and user.has_perm("accounts.publish_flow")


def editors_only(view=None, *, page=False):
    """Admins and Managers. A page sends a visitor to sign in; a JSON view answers 401."""

    def decorate(view):
        @wraps(view)
        def checked(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if page:
                    return redirect_to_login(request.get_full_path())
                return JsonResponse({"error": "Sign in again."}, status=401)
            if not _may_edit(request.user):
                if page:
                    raise PermissionDenied
                return JsonResponse({"error": "You may not edit the chat."}, status=403)
            return view(request, *args, **kwargs)

        return never_cache(checked)

    return decorate(view) if view else decorate


def _flow(flow_id):
    return get_object_or_404(Flow.objects.select_related("published", "edited_by"), pk=flow_id)


def _clean(value):
    """Request data without the characters PostgreSQL cannot hold: NUL and lone surrogates."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "ignore").decode()
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value


def _body(request):
    """The posted JSON object with a whole number "rev", or None."""
    try:
        data = json.loads(request.body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or type(data.get("rev")) is not int:
        return None
    return _clean(data)


def _bad():
    return JsonResponse({"error": "That request could not be read."}, status=400)


def _issue(issue):
    return {
        "level": issue.level,
        "code": issue.code,
        "step": issue.step,
        "button": issue.button,
        "message": issue.message,
    }


def _panel(request, flow, step, cat, found):
    """What flows/panel.html is given."""
    context = panel.context(flow.draft, step, cat, found, service.may_set_custom(request.user))
    return render_to_string("flows/panel.html", context, request=request)


def _payload(request, flow, selected="", notice="", ok=False):
    """Everything the page needs to redraw."""
    graph, cat = flow.draft, catalog()
    found = check(graph, cat, service.team())
    step = edits.find_step(graph, selected)
    nodes, lines = edits.elements(graph, step and step["id"], found)
    errors = [i for i in found if i.level == ERROR]
    warnings = [i for i in found if i.level != ERROR]
    mine = FlowEdit.objects.filter(flow=flow, user=request.user)
    return {
        "nodes": nodes,
        "edges": lines,
        "panel": _panel(request, flow, step, cat, found),
        "warnings": render_to_string(
            "flows/warnings.html", {"errors": errors, "warnings": warnings}
        ),
        "issues": [_issue(i) for i in found],
        "rev": flow.draft_rev,
        "canUndo": mine.filter(undone=False).exists(),
        "canRedo": mine.filter(undone=True).exists(),
        "others": service.others(flow, request.user),
        "selected": step["id"] if step else "",
        "dirty": service.is_dirty(flow),
        "version": flow.published.number if flow.published else None,
        "notice": notice,
        "ok": ok,  # the notice is good news, not a warning
        "testMode": SiteSettings.load().test_mode or settings.FORCE_TEST_MODE,
    }


def _stale(request, stale, selected=""):
    """409 with the chart as it is now, and who changed it."""
    flow = _flow(stale.flow.pk)
    who = flow.edited_by
    if who is None or who == request.user:
        notice = CHANGED_ELSEWHERE
    else:
        notice = CHANGED_BY_OTHER.format(service.display_name(who))
    return JsonResponse(_payload(request, flow, selected, notice), status=409)


@editors_only(page=True)
@require_GET
def edit(request, flow_id):
    return render(request, "flows/editor.html", {"flow": _flow(flow_id)})


@editors_only
@require_GET
def state(request, flow_id):
    return JsonResponse(_payload(request, _flow(flow_id), request.GET.get("selected", "")))


@editors_only
@require_POST
def change(request, flow_id):
    _flow(flow_id)
    data = _body(request)
    if data is None or not isinstance(data.get("op"), str):
        return _bad()
    selected = data.get("selected")
    selected = selected if isinstance(selected, str) else ""
    try:
        _, notice, show = service.change(flow_id, data["rev"], data["op"], data, request.user)
    except service.Stale as stale:
        return _stale(request, stale, selected)
    selected = selected if show is None else show
    return JsonResponse(_payload(request, _flow(flow_id), selected, notice))


@editors_only
@require_GET
def ping(request, flow_id):
    flow = _flow(flow_id)
    names = service.ping(flow, request.user)
    by = service.display_name(flow.edited_by) if flow.edited_by else ""
    return JsonResponse({"rev": flow.draft_rev, "others": names, "by": by})


def _published(request, flow_id, version, found, notice, data, status=200):
    selected = data.get("selected")
    payload = _payload(request, _flow(flow_id), selected if isinstance(selected, str) else "")
    payload |= {
        "ok": status == 200 and not any(i.level == ERROR for i in found),
        "published": version is not None,
        "issues": [_issue(i) for i in found],
        "notice": notice,
    }
    return JsonResponse(payload, status=status)


@editors_only
@require_POST
def publish(request, flow_id):
    _flow(flow_id)
    data = _body(request)
    if data is None or not isinstance(data.get("note", ""), str):
        return _bad()
    try:
        flow, version, found = service.publish(
            flow_id, data["rev"], data.get("note", "").strip(), request
        )
    except service.Stale as stale:
        return _stale(request, stale)
    if any(i.level == ERROR for i in found):
        notice = "Not published. Fix the problems listed first."
        return _published(request, flow_id, None, found, notice, data, status=422)
    if version:
        notice = f"Published as version {version.number}."
    else:
        notice = service.NOTHING_NEW.format(flow.published.number)
    return _published(request, flow_id, version, found, notice, data)


@editors_only
@require_POST
def discard(request, flow_id):
    _flow(flow_id)
    data = _body(request)
    if data is None:
        return _bad()
    try:
        service.discard(flow_id, data["rev"], request.user)
    except service.Stale as stale:
        return _stale(request, stale)
    notice = "Your unpublished changes were discarded. Undo brings them back."
    return JsonResponse(_payload(request, _flow(flow_id), "", notice, ok=True))


@editors_only
@require_GET
def versions(request, flow_id):
    flow = _flow(flow_id)
    return JsonResponse(
        {
            "versions": service.versions(flow),
            "rev": flow.draft_rev,
            "dirty": service.is_dirty(flow),
        }
    )


@editors_only
@require_POST
def restore(request, flow_id, number):
    _flow(flow_id)
    data = _body(request)
    if data is None:
        return _bad()
    try:
        _, version, found = service.restore(flow_id, data["rev"], number, request)
    except service.Stale as stale:
        return _stale(request, stale)
    except FlowVersion.DoesNotExist:
        return JsonResponse({"error": "There is no such version."}, status=404)
    except service.Refused as refused:
        return JsonResponse({"error": str(refused)}, status=403)
    if version:
        notice = f"Version {number} is live again, as version {version.number}."
    elif any(i.level == ERROR for i in found):
        notice = service.DRAFT_ONLY.format(number)
    else:
        notice = service.ALREADY_LIVE
    return _published(request, flow_id, version, found, notice, data)


# The test chat: the public chat's templates, run on the draft.


def _test_context(request, flow, result, view):
    step = result.state.step
    if step.startswith("@"):
        step = result.state.resume or ""
    return chat._context(
        request,
        test=True,
        token=testchat.sign(flow, request.user, result.state),
        seq=result.state.seq,
        lines=testchat.lines(result),
        post_url=reverse("flows:test_event", args=[flow.pk]),
        test_step=step,
        test_rev=flow.draft_rev,
        **chat._screen(view, None),
    ) | {"can_restart": True}


@editors_only(page=True)
@require_GET
@xframe_options_sameorigin
def test_chat(request, flow_id):
    """The first screen of the draft, for the iframe beside the chart."""
    flow = _flow(flow_id)
    try:
        result = engine.start(load_graph(flow.draft), catalog(), timezone.now())
        context = _test_context(request, flow, result, result.view)
        context |= {"version": True, "host": f"{request.scheme}://{request.get_host()}"}
    except Exception:  # a half-built draft must not be an error page
        log.exception("test chat of flow %s", flow.pk)
        context = chat._context(request, test=True, problem=TEST_BROKEN)
    response = render(request, "chat/frame.html", context)
    response["Content-Security-Policy"] = csp.OWN_FRAME
    return response


@editors_only
@require_POST
def test_event(request, flow_id):
    flow = _flow(flow_id)
    what = chat._event(request.POST)
    if what is None:
        return HttpResponseBadRequest("bad request")
    read = testchat.read(request.POST.get("t", ""), flow, request.user)
    if read is None or read[1] != flow.draft_rev:
        return chat._gone(request, TEST_CHANGED)
    try:
        graph, cat = load_graph(flow.draft), catalog()
        result = engine.handle(graph, read[0], what, cat, timezone.now())
        context = _test_context(request, flow, result, result.view)
    except Exception:
        log.exception("test chat of flow %s", flow.pk)
        return chat._gone(request, TEST_BROKEN)
    return render(request, "chat/reply.html", context | {"log_swap": "beforeend"})
