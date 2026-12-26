"""Meta's webhook for the Page.

https://developers.facebook.com/docs/messenger-platform/webhooks

Meta signs each post with the app secret, wants a 200 within seconds, repeats what was not
taken and may repeat what was. So a post is checked, stored once and answered; jobs do the rest.
The posted data is never logged.
"""

import hashlib
import hmac
import json
import logging

from django.db import transaction
from django.http import HttpResponse, HttpResponseForbidden
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods

from apps.core import jobs, secrets
from apps.core.models import Secret

from . import talk
from .models import MessengerEvent, MessengerSettings, MessengerThread
from .tasks import ordered, process_event

log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024  # the proxy has the same cap
TEXT = 2000
Kind = MessengerEvent.Kind


@csrf_exempt
@require_http_methods(["GET", "POST"])
@never_cache
@sensitive_variables()
def webhook(request):
    if request.method == "GET":
        return _verify(request)
    return _receive(request)


@sensitive_variables()
def _verify(request):
    """Meta asks once, when the address is typed into the app, to see the verify token."""
    token = (secrets.get(Secret.Name.META_VERIFY_TOKEN) or "").strip()
    query = request.GET
    given = query.get("hub.verify_token", "")
    if (
        token
        and query.get("hub.mode") == "subscribe"
        and hmac.compare_digest(given.encode("utf-8", "replace"), token.encode())
    ):
        return HttpResponse(query.get("hub.challenge", "")[:200], content_type="text/plain")
    return HttpResponseForbidden("wrong verify token", content_type="text/plain")


@sensitive_variables()
def _receive(request):
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY:
            return HttpResponse(status=413)
    except ValueError:
        return HttpResponse(status=400)
    given = request.headers.get("X-Hub-Signature-256", "")
    if not given:
        return _unsigned()
    secret = (secrets.get(Secret.Name.META_APP_SECRET) or "").strip()
    if not secret:
        # Meta sends it again later, by which time the secret may have been saved.
        response = HttpResponse("not set up", status=503, content_type="text/plain")
        # Anyone can post here: without this each one would mail an error to the admins.
        response._has_been_logged = True
        return response
    body = request.body
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode()):
        return _unsigned()
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return HttpResponse("not JSON", status=400, content_type="text/plain")
    _take(data)
    return HttpResponse("EVENT_RECEIVED", content_type="text/plain")


def _unsigned():
    return HttpResponseForbidden("bad signature", content_type="text/plain")


def _list(value):
    return value if isinstance(value, list) else []


def _dict(value):
    return value if isinstance(value, dict) else {}


def _text(value, most=200):
    return str(value or "").replace("\x00", "")[:most]


@sensitive_variables()
def _take(data):
    config = MessengerSettings.load()
    if _dict(data).get("object") != "page" or config.mode == MessengerSettings.Mode.OFF:
        return
    for entry in _list(data.get("entry")):
        entry = _dict(entry)
        if config.page_id and str(entry.get("id")) != config.page_id:
            continue
        # "standby" holds what another receiver is in charge of answering.
        for field in ("messaging", "standby"):
            for item in _list(entry.get(field)):
                found = _read(_dict(item), standby=field == "standby")
                if found:
                    _store(*found)


@sensitive_variables()
def _read(item, *, standby):
    """(psid, kind, key, data) of one thing Meta posted, or None for what we do not use."""
    message, postback = _dict(item.get("message")), _dict(item.get("postback"))
    referral = _referral(item.get("referral"))
    who = "sender"
    if message.get("is_echo"):
        if message.get("metadata") == talk.MARK:
            return None  # our own
        kind, who = Kind.ECHO, "recipient"
        key = message.get("mid")
        fields = {
            "metadata": _text(message.get("metadata")),
            "app_id": _text(message.get("app_id")),
        }
    elif message:
        kind, key = Kind.MESSAGE, message.get("mid")
        attachments = _list(message.get("attachments"))
        fields = {
            "text": _text(message.get("text"), TEXT),
            "payload": _text(_dict(message.get("quick_reply")).get("payload"), 1000),
            "attachment": _text(_dict(attachments[0]).get("type"), 30) if attachments else "",
            "referral": _referral(message.get("referral")),
        }
    elif postback:
        kind, key = Kind.POSTBACK, postback.get("mid")
        payload = _text(postback.get("payload"), 1000)
        ours = payload in (talk.START, talk.PERSON) or payload.startswith("khe|")
        fields = {
            "payload": payload,
            # A button of somebody else's making is read by its title.
            "text": "" if ours else _text(postback.get("title"), TEXT),
            "referral": _referral(postback.get("referral")),
        }
    elif referral:
        kind, key, fields = Kind.REFERRAL, None, {"referral": referral}
    else:
        return None
    psid = str(_dict(item.get(who)).get("id") or "")
    if not (psid.isascii() and psid.isalnum() and len(psid) <= 64):
        return None
    key = str(key or "")
    if not key or len(key) > 190:
        whole = json.dumps(item, sort_keys=True).encode()
        key = "sha:" + hashlib.sha256(whole).hexdigest()
    return psid, kind, key, fields | {"standby": standby}


def _referral(value):
    """The ad or m.me link that brought the person."""
    value = _dict(value)
    found = {
        "ref": _text(value.get("ref")),
        "ad_id": _text(value.get("ad_id"), 50),
        "source": _text(value.get("source"), 30),
    }
    return {name: text for name, text in found.items() if text}


@transaction.atomic
def _store(psid, kind, key, fields):
    """One row and one job for each thing, however often Meta sends it."""
    thread, _ = MessengerThread.objects.get_or_create(psid=psid)
    event, new = MessengerEvent.objects.get_or_create(
        key=f"{kind}:{key}", defaults={"thread": thread, "kind": kind, "data": fields}
    )
    if new:
        # One at a time for each person, in the order they arrived.
        jobs.defer(process_event, opts=ordered(f"messenger:{thread.pk}"), event_id=event.pk)
