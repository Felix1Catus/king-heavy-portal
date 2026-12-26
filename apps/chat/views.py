"""The public chat pages (chat.md sections 5 and 6). No cookies, no sign-in.

The visitor's token travels in POST bodies only. Expected refusals are HTTP 200 fragments,
because htmx does not show the body of an error status.
"""

import logging
import re
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path

import phonenumbers
from django.conf import settings
from django.db import Error
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_safe

from apps.core import normalize
from apps.core.activity import client_ip
from apps.core.models import SiteSettings
from chatengine import engine
from chatengine.types import Agree, Answer, Back, Confirm, Handover, Press, Restart, Skip

from . import limits, service, turnstile
from .models import ChatMessage, ChatSession

log = logging.getLogger(__name__)

MAX_BODY = 16 * 1024  # the proxy has the same cap
WIDGET = Path(__file__).parent / "static" / "chat" / "widget.js"
HONEYPOT = "company_url"  # a field no person sees; only a bot fills it in
SITE = re.compile(r"(https?://)?(\*\.)?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*(:[0-9]{1,5})?")

FRAME_CSP = (
    "default-src 'none'; script-src 'self' https://challenges.cloudflare.com; "
    "frame-src https://challenges.cloudflare.com; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors "
)

PLAIN = {"press", "answer", "skip", "agree", "confirm", "back", "restart", "handover"}


def _office(site):
    """The office number as (link, shown), or None when it is not set."""
    if not site.office_phone:
        return None
    try:
        number = phonenumbers.parse(site.office_phone, "US")
    except phonenumbers.NumberParseException:
        return None
    shown = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.NATIONAL)
    return site.office_phone, shown


def _sites(site):
    """The website origins that may show the chat. Anything that is not one is dropped."""
    found = []
    for entry in site.frame_ancestors:
        entry = entry.strip().rstrip("/")
        if SITE.fullmatch(entry):
            found.append(entry if "://" in entry else f"https://{entry}")
    return found


def _own_origin(request):
    return f"{request.scheme}://{request.get_host()}"


def _allowed_host(request, site, host):
    """The page around the frame, if it may hear from it."""
    if host == _own_origin(request):
        return host
    for entry in _sites(site):
        scheme, _, name = entry.partition("://")
        if host == entry:
            return host
        if name.startswith("*.") and re.fullmatch(
            rf"{scheme}://[A-Za-z0-9.-]+{re.escape(name[1:])}", host
        ):
            return host
    return ""


def _context(request, **more):
    site = SiteSettings.load()
    return {"office": _office(site), "site": site, "honeypot": HONEYPOT, **more}


def _screen(view, session=None):
    """What the screen template needs about the current step."""
    flags = session.state.get("flags", []) if session else []
    status = session.status if session else "open"
    return {
        "view": view,
        "final": status in ("confirmed", "handed_over"),
        "lead_ref": session.public_id if status in ("confirmed", "handed_over") else "",
        # Already asking for the number so a person can call: the button would do nothing.
        "can_hand_over": not (view.kind == "phone" and "handover_pending" in flags),
        "can_restart": session is not None,
        "has_boxes": any(c.type == "box" for c in view.controls),
    }


def _reply(request, turn, token, swap):
    """The next screen, and the lines to put in the transcript."""
    context = _context(
        request,
        token=token,
        seq=turn.session.state["seq"],
        lines=turn.lines,
        log_swap=swap,
        **_screen(turn.view, turn.session),
    )
    return render(request, "chat/reply.html", context)


def _notice(request, message, reset=False):
    """A short refusal above the screen, which stays as it is with what was typed."""
    response = render(request, "chat/notice.html", _context(request, message=message, reset=reset))
    response["HX-Retarget"] = "#notice"
    response["HX-Reswap"] = "innerHTML"
    return response


def _gone(request, title, again=True):
    """The chat cannot go on: say why and give the phone number."""
    return render(request, "chat/gone.html", _context(request, title=title, again=again))


def public_post(view):
    """A POST from our own frame: small, from this origin, never cached."""

    @wraps(view)
    def checked(request):
        try:
            length = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            return HttpResponseBadRequest("bad request")
        if length > MAX_BODY:
            return HttpResponse("too large", status=413)
        # No cookie is involved, so this is not about forged requests: only our pages post here.
        if request.headers.get("Origin") not in (_own_origin(request), settings.PUBLIC_BASE_URL):
            return HttpResponseForbidden("wrong origin")
        return view(request)

    return csrf_exempt(require_POST(never_cache(checked)))


def _event(post):
    """The posted fields as an engine event, or None."""
    kind, _, button = post.get("type", "").partition(":")
    if kind not in PLAIN:
        return None
    try:
        seq = int(post.get("seq", ""))
    except ValueError:
        return None
    match kind:
        case "press":
            return Press(seq=seq, button=button, chosen=tuple(post.getlist("chosen")))
        case "answer":
            return Answer(seq=seq, text=post.get("text", ""))
        case "agree":
            return Agree(seq=seq, ticked=tuple(post.getlist("ticked")))
        case _:
            return {
                "skip": Skip,
                "confirm": Confirm,
                "back": Back,
                "restart": Restart,
                "handover": Handover,
            }[kind](seq=seq)


def _too_many_for_number(event, session_pk=None):
    """One phone number is taken in only so many chats a day."""
    if not isinstance(event, Answer):
        return False
    # Read as the engine reads it, or padding the number would slip past the limit.
    text = engine.typed_text(event.text)
    if len(text) > 60:
        return False
    number = normalize.phone(text)
    if number is None:
        return False
    since = datetime.now(UTC) - timedelta(days=1)
    others = ChatSession.objects.filter(phone=number.e164, created_at__gte=since)
    return others.exclude(pk=session_pk).count() >= settings.CHAT_SESSIONS_PER_PHONE_DAY


TRY_LATER = "That was a lot of tries. Please wait a few minutes, or call us."
HAVE_IT = "We already have your request for this number. Please call us."


@require_safe
@never_cache
@xframe_options_exempt
def frame(request):
    """The shell and the first screen of the published version. Writes nothing."""
    version = service.published()
    site = SiteSettings.load()
    query = request.GET
    page = query.get("page", "")[:2000]
    carried = {k: query[k][:200] for k in service.TRACKING if query.get(k)}
    if page.startswith(("http://", "https://")):
        carried["page"] = page
    context = _context(
        request,
        host=_allowed_host(request, site, query.get("host", "")),
        version=version,
        carried=carried,
    )
    if version:
        opening = service.first_screen(version)
        context |= _screen(opening.view)
        context |= {
            "seq": opening.state.seq,
            "lines": [e for e in opening.effects if hasattr(e, "role")],
            "turnstile_key": turnstile.site_key(),
            "turnstile_js": turnstile.SCRIPT,
            "turnstile_action": settings.TURNSTILE_ACTION,
        }
    response = render(request, "chat/frame.html", context)
    ancestors = " ".join(["'self'", *_sites(site)])
    response["Content-Security-Policy"] = FRAME_CSP + ancestors
    return response


@public_post
def start(request):
    """A visitor's first event: check it is a person, then make the session."""
    post = request.POST
    event = _event(post)
    if event is None:
        return HttpResponseBadRequest("bad request")
    if post.get(HONEYPOT):
        return _notice(request, "That did not go through. Please call us.")
    ip = client_ip(request)
    key = f"chat.start.{limits.address_key(ip)}"
    if limits.over(key, 600, settings.CHAT_STARTS_PER_10_MIN) or limits.over(
        key, 86400, settings.CHAT_STARTS_PER_DAY
    ):
        return _notice(request, TRY_LATER, reset=True)
    if _too_many_for_number(event):
        return _notice(request, HAVE_IT)
    if not turnstile.passed(post.get("cf-turnstile-response", ""), ip):
        return _notice(
            request, "We could not check your browser. Please try again, or call us.", reset=True
        )
    turn = service.start(
        post.get("version", ""),
        event,
        ip,
        request.headers.get("User-Agent", ""),
        page_url=post.get("page", ""),
        tracking={k: post[k] for k in service.TRACKING if post.get(k)},
    )
    if turn is None:
        return _gone(request, "Chat is not available right now.", again=False)
    if turnstile.secret():
        ChatSession.objects.filter(pk=turn.session.pk).update(human_checked_at=datetime.now(UTC))
    return _reply(request, turn, turn.token, "innerHTML")


TIMED_OUT = "This chat timed out."


@public_post
def resume(request):
    """The transcript and current screen after a reload."""
    token = request.POST.get("t", "")
    turn = service.resume(token)
    if turn is None:
        return _gone(request, TIMED_OUT)
    return _reply(request, turn, token, "innerHTML")


@public_post
def event(request):
    """Every later event. It never makes a session."""
    post = request.POST
    token = post.get("t", "")
    what = _event(post)
    if what is None:
        return HttpResponseBadRequest("bad request")
    session = service.live(token).only("pk", "created_at").first()
    if session is None:
        return _gone(request, TIMED_OUT)
    if post.get(HONEYPOT):
        return _notice(request, "That did not go through. Please call us.")
    if limits.over(f"chat.event.{session.pk}", 60, settings.CHAT_EVENTS_PER_MINUTE):
        return _notice(request, TRY_LATER)
    # One token must not be able to fill the database by going back and starting over.
    if ChatMessage.objects.filter(session=session.pk).count() >= settings.CHAT_LINES_PER_SESSION:
        return _gone(request, "Please call us and we will take your request.", again=False)
    failures = f"chat.fail.{session.pk}"
    if limits.count(failures, session.created_at) >= settings.CHAT_FAILURES_PER_SESSION:
        return _gone(request, "Please call us and we will take your request.", again=False)
    if _too_many_for_number(what, session.pk):
        return _notice(request, HAVE_IT)
    turn = service.submit(token, what, client_ip(request), request.headers.get("User-Agent", ""))
    if turn is None:
        return _gone(request, TIMED_OUT)
    if turn.errors:
        limits.bump(failures, session.created_at)
    return _reply(request, turn, token, "beforeend")


@require_safe
@never_cache
def health(request):
    """For the uptime monitor: the database answers and a flow is published."""
    try:
        ok = service.published() is not None
    except Error:
        log.exception("chat health: database unreachable")
        ok = False
    response = HttpResponse(
        "ok" if ok else "fail", status=200 if ok else 503, content_type="text/plain"
    )
    # The monitor raises this alarm itself; without this Django would mail an error on every probe.
    response._has_been_logged = True
    return response


@require_safe
def widget(request):
    """The loader the website includes. A short cache, so that a fix reaches visitors soon."""
    response = HttpResponse(WIDGET.read_bytes(), content_type="text/javascript; charset=utf-8")
    response["Cache-Control"] = "public, max-age=300"
    return response


@require_safe
@never_cache
def test_page(request):
    """A stand-in for the website, to try the chat as a visitor would."""
    return render(request, "chat/test_page.html", _context(request))
