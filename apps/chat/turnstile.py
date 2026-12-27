"""Cloudflare Turnstile at chat start (chat.md section 5).

On only when both the site key (Settings or the server) and the secret key (provider keys) are
there; otherwise
the check is skipped and the rate limits and honeypot are what stands.
"""

import json
import logging
import re
import urllib.parse
import urllib.request
import uuid

from django.conf import settings

from apps.core import secrets
from apps.core.models import Secret, SiteSettings

log = logging.getLogger(__name__)

VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js"
DUMMY = re.compile(r"[123]x0+[A-Za-z]{0,2}")  # Cloudflare's published test secrets


def _public():
    """The site key: Settings' own, else the server's."""
    typed = SiteSettings.objects.filter(pk=1).values_list("turnstile_site_key", flat=True).first()
    return (typed or "").strip() or settings.TURNSTILE_SITE_KEY


def secret():
    """The secret key, or None when Turnstile is off."""
    public = _public()
    if not public:
        return None
    found = secrets.get(Secret.Name.TURNSTILE_SECRET)
    # The secret pasted into the site key box must not be put into a page.
    return None if found == public else found


def site_key():
    return _public() if secret() else ""


def _ask(fields):
    """POST to Cloudflare. Tests replace this."""
    body = urllib.parse.urlencode(fields).encode()
    with urllib.request.urlopen(VERIFY, body, timeout=5) as response:  # noqa: S310 (fixed URL)
        return json.load(response)


def passed(response, ip):
    """True if Turnstile is off, or Cloudflare vouches for this visitor. An outage is a no."""
    key = secret()
    if key is None:
        return True
    if not response or len(response) > 2048:
        return False
    fields = {"secret": key, "response": response, "idempotency_key": str(uuid.uuid4())}
    if ip:
        fields["remoteip"] = ip
    try:
        answer = _ask(fields)
    except (OSError, ValueError):
        log.warning("turnstile: could not be checked")
        return False
    if answer.get("success") is not True:
        return False
    if DUMMY.fullmatch(key):
        return True
    host, action = settings.TURNSTILE_HOSTNAME, settings.TURNSTILE_ACTION
    return (not host or answer.get("hostname") == host) and answer.get("action") == action
