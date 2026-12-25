"""Read-only access to Towbook: sign in, then read call records.

The request for calls is the one the team's "Towbook Reports" browser extension makes
(background.js: searchPage), paged the same way (js/core.js: fetchCalls). Towbook publishes no API
for it, so any of this can change without notice.

Read-only by construction: `_request` refuses everything but

    GET  /Security/Login.aspx    the sign-in form
    POST /Security/Login.aspx    signing in, the only thing ever sent to Towbook
    GET  /api/calls/Search       one page of calls

on https://app.towbook.com, and no redirect is followed. An error says what happened in words and
never carries a password, a cookie or anything Towbook answered.
"""

import contextlib
import http.client
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit

from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

HOST = "app.towbook.com"
LOGIN_PATH = "/Security/Login.aspx"
SEARCH_PATH = "/api/calls/Search"
ALLOWED = frozenset({("GET", LOGIN_PATH), ("POST", LOGIN_PATH), ("GET", SEARCH_PATH)})

USER_AGENT = "portal-import/1.0"
TIMEOUT = 20  # seconds for one request, from start to last byte
SIGN_IN_BUDGET = 25  # seconds after which signing in sends no further request
MAX_REPLY = 20 * 1024 * 1024  # bytes of one answer
MAX_PAGES = 500  # what the extension lets one search ask for
PAUSE = 0.3  # seconds between pages, so as not to lean on Towbook
TIME_BUDGET = 15 * 60  # seconds for one whole read
OLD_MARGIN = timedelta(days=14)  # a call can finish well after it was made
NEWEST_ID = 2**31 - 1

CHANGED = "Towbook's sign-in page has changed, so the portal can't sign in. Upload a file instead."
UNREACHABLE = "The portal could not reach Towbook. Try again in a few minutes."
RESHAPED = "Towbook's list of calls has changed shape. Upload a file instead."
CAPTCHA = (
    "Towbook asked for a human check (captcha), which the portal cannot pass. "
    "Upload a file instead."
)
_EXPIRED = re.compile(r"max-age=0(;|$)|01-jan-1970")


class TowbookError(Exception):
    """Something to tell the person, in words."""


class SignedOut(TowbookError):
    def __init__(self):
        super().__init__("Towbook ended the sign-in. Sign in again.")


@dataclass
class Reply:
    status: int
    body: bytes = b""
    cookies: list = field(default_factory=list)  # the Set-Cookie headers
    location: str = ""

    @property
    def text(self):
        return self.body.decode("utf-8", "replace")


_FIELDS = ("Username", "Password", "bSignIn", "RequestVerificationToken")
_ID = re.compile(r"[0-9]{1,12}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib then raises the 3xx as an HTTPError, which _reply reads


class _Watch:
    """Cuts the connection when a request's time is up.

    The socket's own timeout starts again with every byte, so a reply that dribbles in, headers
    first, would otherwise hold its thread for as long as it likes.
    """

    def __init__(self, seconds):
        self.cut_off = False
        self._sockets = []
        self._timer = threading.Timer(seconds, self._cut)
        self._timer.daemon = True

    def __enter__(self):
        self._timer.start()
        return self

    def __exit__(self, *error):
        self._timer.cancel()

    def _cut(self):
        self.cut_off = True
        for sock in self._sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def hold(self, sock):
        self._sockets.append(sock)
        if self.cut_off:  # the time ran out while it was connecting
            self._cut()

    def handlers(self):
        """urllib handlers whose connections this watch can cut."""
        watch = self

        def watched(base):
            class Watched(base):
                def connect(self):
                    super().connect()
                    watch.hold(self.sock)

            return Watched

        class Plain(urllib.request.HTTPHandler):
            def http_open(self, request):
                return self.do_open(watched(http.client.HTTPConnection), request)

        class Secure(urllib.request.HTTPSHandler):
            def https_open(self, request):
                connection = watched(http.client.HTTPSConnection)
                return self.do_open(connection, request, context=self._context)

        return Plain(), Secure()


def _reply(response, deadline):
    body = bytearray()
    while chunk := response.read1(65536):  # as it arrives, so that the clock is looked at
        body += chunk
        if len(body) > MAX_REPLY:
            raise TowbookError(
                "Towbook sent more than the portal reads. Choose a shorter date range."
            )
        if time.monotonic() > deadline:
            raise TowbookError(UNREACHABLE)
    if getattr(response, "length", None):  # it stopped short of the size it announced
        raise TowbookError(UNREACHABLE)
    return Reply(
        response.status,
        bytes(body),
        response.headers.get_all("Set-Cookie") or [],
        response.headers.get("Location", ""),
    )


@sensitive_variables()
def https_transport(method, url, headers, body):
    """The real one. TLS is checked, as urllib does by default."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310
    deadline = time.monotonic() + TIMEOUT
    watch = _Watch(TIMEOUT)
    opener = urllib.request.build_opener(_NoRedirect, *watch.handlers())
    try:
        with watch:
            try:
                with opener.open(request, timeout=TIMEOUT) as response:
                    reply = _reply(response, deadline)
            except urllib.error.HTTPError as error:  # every 3xx, 4xx and 5xx
                with error:
                    reply = _reply(error, deadline)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        # From None: the cause can quote the request, and the request holds the password.
        raise TowbookError(UNREACHABLE) from None
    if watch.cut_off:  # what arrived before the cut can look like a whole answer
        raise TowbookError(UNREACHABLE)
    return reply


class Session:
    """Towbook's cookies, and the only way to send a request with them."""

    @sensitive_variables()
    def __init__(self, transport, cookies=None):
        self.transport = transport
        self.cookies = dict(cookies or {})
        self.deadline = None  # a time.monotonic() after which nothing more is sent

    @sensitive_variables()
    def _request(self, method, path, query=None, form=None, headers=None):
        if (method, path) not in ALLOWED:
            raise TowbookError(f"The portal does not send {method} {path} to Towbook.")
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise TowbookError(UNREACHABLE)
        url = f"https://{HOST}{path}" + (f"?{urlencode(query)}" if query else "")
        sent = {"User-Agent": USER_AGENT, **(headers or {})}
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        body = None
        if form is not None:
            body = urlencode(form).encode()
            sent["Content-Type"] = "application/x-www-form-urlencoded"
            sent["Origin"] = f"https://{HOST}"
            sent["Referer"] = url
        reply = self.transport(method, url, sent, body)
        self._keep_cookies(reply.cookies)
        return reply

    def _keep_cookies(self, headers):
        for header in headers:
            first, _, attributes = header.partition(";")
            name, equals, value = first.strip().partition("=")
            if not equals or not name:
                continue
            if not value or _EXPIRED.search(attributes.lower().replace(" ", "")):
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value


class _Form(HTMLParser):
    """The form of a page that has a password box: its inputs in order."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self._open = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self._open = {"action": attrs.get("action") or "", "inputs": []}
            self.forms.append(self._open)
        elif tag in ("input", "button") and self._open is not None:
            kind = (attrs.get("type") or ("submit" if tag == "button" else "text")).lower()
            if name := attrs.get("name"):
                self._open["inputs"].append((kind, name, attrs.get("value") or ""))

    def handle_endtag(self, tag):
        if tag == "form":
            self._open = None


def _sign_in_form(page):
    """What to send back with the username and password, or None if the form is not the one seen.

    Only the hidden fields and the sign-in button go back: never another button the page may grow,
    which could ask for something else, such as a password reset.
    """
    parser = _Form()
    parser.feed(page)
    for form in parser.forms:
        inputs = {name: (kind, value) for kind, name, value in form["inputs"]}
        if not all(name in inputs for name in _FIELDS) or inputs["Password"][0] != "password":
            continue
        action = urlsplit(urljoin(f"https://{HOST}{LOGIN_PATH}", form["action"]))
        if (action.scheme, action.netloc, action.path.lower()) != (
            "https",
            HOST,
            LOGIN_PATH.lower(),
        ):
            return None  # the password would go somewhere else
        kept = {name: value for kind, name, value in form["inputs"] if kind == "hidden"}
        kept["bSignIn"] = inputs["bSignIn"][1]
        return kept
    return None


_HUMAN_CHECK = ("g-recaptcha", "recaptcha/api", "h-captcha", "hcaptcha", "cf-turnstile")
_SECOND_CODE = ("two-factor", "two factor", "twofactor", "verification code", "authenticator app")
# Statements only: a sign-in page may always carry a "Locked out?" link.
_LOCKED_OUT = ("account is locked", "account has been locked", "been locked out", "too many failed")


def _refusal(reply, blank):
    """Why the sign-in did not take, as far as the answer says.

    `blank` is the sign-in page as it was before anything was sent. Words it always carries, such
    as a two-factor link or what too many failed tries lead to, say nothing about this sign-in
    unless the answer has them more often.
    """
    page, blank = (reply.text + " " + reply.location).lower(), blank.lower()

    def says(words):
        return any(page.count(word) > blank.count(word) for word in words)

    if says(_LOCKED_OUT):
        return (
            "Towbook says the account is locked or was tried too often. Do not try again here: "
            "sign in at app.towbook.com to sort it out."
        )
    if says(_HUMAN_CHECK):
        return CAPTCHA
    if says(_SECOND_CODE):
        return (
            "Towbook asked for a second code, which the portal cannot give. Upload a file instead."
        )
    return "Towbook did not accept that username and password."


@sensitive_variables()
def sign_in(username, password, transport):
    """A signed-in Session, or TowbookError. The password is used here and nowhere else."""
    session = Session(transport)
    session.deadline = time.monotonic() + SIGN_IN_BUDGET
    page = session._request("GET", LOGIN_PATH)
    if page.status != 200:
        raise TowbookError(f"Towbook's sign-in page answered {page.status}. {UNREACHABLE}")
    if any(word in page.text.lower() for word in _HUMAN_CHECK):
        raise TowbookError(CAPTCHA)
    form = _sign_in_form(page.text)
    if form is None:
        raise TowbookError(CHANGED)
    form |= {"Username": username, "Password": password}
    answer = session._request("POST", LOGIN_PATH, form=form)
    if answer.status == 429:
        raise TowbookError("Towbook says there were too many tries. Wait a while.")
    if answer.status >= 500:
        raise TowbookError(f"Towbook answered {answer.status} to the sign-in. Try again later.")
    # Whatever the answer looks like, the proof is whether calls can now be read.
    try:
        search_page(session, 1, NEWEST_ID, timezone.now().date() + timedelta(days=1))
    except SignedOut:
        raise TowbookError(_refusal(answer, page.text)) from None
    session.deadline = None
    return session


@sensitive_variables("session", "reply")
def search_page(session, page, start_at_id, end_date):
    """One page of calls, newest first, as Towbook sends them."""
    query = {
        "page": page,
        "startAtId": start_at_id,
        "endDate": end_date.strftime("%m/%d/%Y"),
        "_": int(time.time() * 1000),
    }
    headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
    }
    reply = session._request("GET", SEARCH_PATH, query=query, headers=headers)
    if reply.status in (401, 403) or 300 <= reply.status < 400:
        raise SignedOut
    if reply.status == 429:
        raise TowbookError("Towbook asked the portal to slow down. Try again later.")
    if reply.status != 200:
        raise TowbookError(f"Towbook answered {reply.status}. Try again later.")
    try:
        data = json.loads(reply.body)
    except ValueError:
        raise SignedOut from None  # a sign-in page where the data should be
    if isinstance(data, dict):
        data = data.get("calls", data.get("results"))
    if not isinstance(data, list):
        raise TowbookError(RESHAPED)
    return [_numbered(call) for call in data]


def _numbered(call):
    """The call with its id as a number. One without is a change of shape, never left out."""
    number = call.get("id") if isinstance(call, dict) else None
    if isinstance(number, str) and _ID.fullmatch(number):
        number = int(number)
    if type(number) is not int:
        raise TowbookError(RESHAPED)
    return call | {"id": number}


def day_of(text):
    """The date a Towbook timestamp starts with, or None."""
    try:
        return date.fromisoformat(str(text or "")[:10])
    except ValueError:
        return None


@sensitive_variables("session")
def fetch_calls(
    session, date_from, date_to, *, keep=lambda call: call, pause=time.sleep, clock=time.monotonic
):
    """Every call up to `date_to`, newest first, back to a little before `date_from`.

    `keep` cuts each call down to what will be used, so that the rest is not held. Returns
    (calls, read_back_to): the second is None when the whole range was read, and else the day of
    the oldest call reached before the page or time limit.
    """
    end = date_to + timedelta(days=1)
    cutoff = date_from - OLD_MARGIN
    calls = {}
    page, start_at, pages, stay = 1, NEWEST_ID, 0, False
    started = clock()
    while True:
        batch = search_page(session, page, start_at, end)
        fresh = [call for call in batch if call["id"] not in calls]
        if not fresh and pages and page > 1:
            # Towbook may want page 1 with only the cursor moved: the extension's fallback.
            again = search_page(session, 1, start_at, end)
            fresh = [call for call in again if call["id"] not in calls]
            stay = stay or bool(fresh)
        pages += 1
        if not fresh:
            return list(calls.values()), None
        calls.update((call["id"], keep(call)) for call in fresh)
        newest = max(filter(None, (day_of(call.get("createDate")) for call in fresh)), default=None)
        if newest and newest < cutoff:
            return list(calls.values()), None
        if pages >= MAX_PAGES or clock() - started > TIME_BUDGET:
            reached = min(filter(None, (day_of(c.get("createDate")) for c in fresh)), default=None)
            return list(calls.values()), reached or date_to
        start_at = min(calls)
        page = 1 if stay else page + 1
        pause(PAUSE)
