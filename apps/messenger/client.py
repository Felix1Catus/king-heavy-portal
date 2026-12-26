"""Talking to Meta. With PROVIDER_MESSENGER=fake (the default) nothing leaves the server.

https://developers.facebook.com/docs/messenger-platform/reference/send-api/
"""

import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlencode

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from apps.core import secrets
from apps.core.models import Secret

log = logging.getLogger(__name__)

TIMEOUT = 15
# Graph error codes that are worth another try: temporary trouble and rate limits.
TRANSIENT = {1, 2, 4, 17, 32, 341, 613, 1200, 80006}
TOKEN_EXPIRED = 190


@dataclass(frozen=True)
class Sent:
    ok: bool
    retry: bool = False  # nothing was sent, and it may work later
    error: str = ""


# What the fake was asked to send, for tests and for a look on a laptop.
outbox = []


@sensitive_variables()
def _keys():
    token = secrets.get(Secret.Name.META_PAGE_TOKEN)
    app_secret = secrets.get(Secret.Name.META_APP_SECRET)
    return (token or "").strip(), (app_secret or "").strip()


@sensitive_variables()
def _post(path, payload):
    """One Graph API call with the Page's token."""
    token, app_secret = _keys()
    if not token:
        return Sent(False, error="no_page_token")
    query = {}
    if app_secret:
        # Proves the call comes from our server, not from somebody who got hold of the token.
        query["appsecret_proof"] = hmac.new(
            app_secret.encode(), token.encode(), hashlib.sha256
        ).hexdigest()
    url = f"https://graph.facebook.com/{settings.META_GRAPH_VERSION}/{path}"
    if query:
        url = f"{url}?{urlencode(query)}"
    request = urllib.request.Request(  # noqa: S310 - the address is fixed above
        url,
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
            response.read()
        return Sent(True)
    except urllib.error.HTTPError as error:
        return _refused(error)
    except urllib.error.URLError as error:
        # The connection never opened (a timeout after sending raises TimeoutError instead).
        return Sent(False, retry=True, error=type(error.reason).__name__)
    except (OSError, ValueError) as error:
        # It may have arrived. Sending again could show the customer the same line twice.
        return Sent(False, error=f"unknown_{type(error).__name__}")


def _refused(error):
    try:
        detail = json.loads(error.read())["error"]
        code, sub = int(detail.get("code", 0)), detail.get("error_subcode")
    except (ValueError, KeyError, TypeError, OSError):
        return Sent(False, retry=error.code >= 500, error=f"http_{error.code}")
    # Meta's message can quote the person's id, so only the numbers are kept.
    reason = f"meta_{code}" + (f"_{sub}" if sub else "")
    if code == TOKEN_EXPIRED:
        log.error("Messenger: Meta refused the Page access token (%s). Save a new one.", reason)
    return Sent(False, retry=code in TRANSIENT, error=reason)


def send(psid, message):
    """Send one message to one person who wrote to the Page."""
    body = {"recipient": {"id": psid}, "messaging_type": "RESPONSE", "message": message}
    if settings.PROVIDER_MESSENGER != "live":
        outbox.append((psid, message))
        return Sent(True)
    return _post("me/messages", body)


def set_profile():
    """The welcome button and the menu under the message box. Meta allows 10 calls in 10 minutes."""
    from .talk import PERSON, START

    profile = {
        "get_started": {"payload": START},
        "persistent_menu": [
            {
                "locale": "default",
                "composer_input_disabled": False,
                "call_to_actions": [
                    {"type": "postback", "title": "Get a quote", "payload": START},
                    {"type": "postback", "title": "Talk to a person", "payload": PERSON},
                ],
            }
        ],
    }
    if settings.PROVIDER_MESSENGER != "live":
        outbox.append(("profile", profile))
        return Sent(True)
    return _post("me/messenger_profile", profile)
