"""Provider webhooks (backend.md section 9). Nothing here logs what was posted.

Twilio signs each post with the account's auth token. Postmark posts with the user and password
of ANYMAIL_WEBHOOK_SECRET; with none set, nobody is let in.
"""

import json
from email.utils import parseaddr

from anymail.signals import inbound as anymail_inbound
from anymail.signals import tracking as anymail_tracking
from anymail.utils import get_request_basic_auth
from anymail.webhooks.postmark import PostmarkInboundWebhookView, PostmarkTrackingWebhookView
from django.conf import settings
from django.http import HttpResponse, HttpResponseForbidden
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST
from twilio.request_validator import RequestValidator

from apps.core import secrets
from apps.core.models import Secret

from . import events
from .handlers import InboundEvent, StatusEvent, twilio_status

EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response/>'


@sensitive_variables()
def _from_twilio(request):
    token = secrets.get(Secret.Name.TWILIO_AUTH_TOKEN)
    account = secrets.get(Secret.Name.TWILIO_ACCOUNT_SID)
    if not (token and account):
        return False
    signed = RequestValidator(token).validate(
        settings.PUBLIC_BASE_URL + request.get_full_path(),
        request.POST,
        request.headers.get("X-Twilio-Signature", ""),
    )
    return signed and request.POST.get("AccountSid") == account


def _twiml():
    return HttpResponse(EMPTY_TWIML, content_type="text/xml")


def _key(request):
    """What makes this post the same as another: its address and its fields."""
    fields = sorted((name, request.POST.getlist(name)) for name in request.POST)
    return json.dumps([request.get_full_path(), fields]).encode()


@csrf_exempt
@require_POST
@never_cache
@sensitive_variables()
def twilio_inbound(request):
    if not _from_twilio(request):
        return HttpResponseForbidden()
    post = request.POST
    sid = post.get("MessageSid", "")
    if sid and post.get("From"):
        event = InboundEvent(
            "twilio",
            sid,
            "sms",
            post["From"],
            post.get("To", ""),
            body=post.get("Body", ""),
            opt_out_type=post.get("OptOutType", ""),
        )
        events.take(event, _key(request))
    return _twiml()


@csrf_exempt
@require_POST
@never_cache
def twilio_status_report(request):
    if not _from_twilio(request):
        return HttpResponseForbidden()
    post = request.POST
    status = twilio_status(post.get("MessageStatus"))
    sid = post.get("MessageSid", "")
    ours = request.GET.get("m", "")
    if status and sid:
        event = StatusEvent(
            "twilio",
            sid,
            int(ours) if ours.isdigit() else None,
            status,
            post.get("ErrorCode", ""),
            channel="sms",
            recipient=post.get("To", ""),
        )
        events.take(event, _key(request))
    return _twiml()


def _postmark(view):
    """anymail's view, behind our own check: without a secret it would let anyone post, and its
    own refusal is logged as an error that mails the admins for every try."""

    @csrf_exempt
    def checked(request):
        secret = settings.ANYMAIL.get("WEBHOOK_SECRET")
        if not secret or not constant_time_compare(get_request_basic_auth(request) or "", secret):
            return HttpResponseForbidden()
        return view.as_view()(request)

    return checked


postmark_tracking = _postmark(PostmarkTrackingWebhookView)
postmark_inbound = _postmark(PostmarkInboundWebhookView)

# Postmark bounce types that mean the address is dead for good, or unwanted.
BOUNCES = {
    "HardBounce": ("bounced", "hard_bounce"),
    "BadEmailAddress": ("bounced", ""),
    "SpamComplaint": ("", "complaint"),
    "SpamNotification": ("", "complaint"),
    "Blocked": ("failed", ""),
    "DMARCPolicy": ("failed", ""),
    "TemplateRenderingFailed": ("failed", ""),
    "SMTPApiError": ("failed", ""),
    "ManuallyDeactivated": ("failed", ""),
}
SUPPRESSED = {
    "HardBounce": "hard_bounce",
    "SpamComplaint": "complaint",
    "ManualSuppression": "email_unsubscribe",
}


def _report(data):
    """(status, code, opt-out) of a Postmark report, or None for one that changes nothing. A soft
    bounce is Postmark still trying: it suppresses nothing and settles nothing."""
    match data.get("RecordType"):
        case "Delivery":
            return "delivered", "", ""
        case "Bounce":
            if found := BOUNCES.get(data.get("Type")):
                status, reason = found
                return status, str(data.get("Type", ""))[:60] if status else "", reason
        case "SpamComplaint":
            return "", "", "complaint"
        case "SubscriptionChange":
            if data.get("SuppressSending") and (
                reason := SUPPRESSED.get(data.get("SuppressionReason"))
            ):
                return "", "", reason
    return None


def on_postmark_report(sender, event, esp_name, **kwargs):
    """anymail.signals.tracking receiver."""
    if esp_name != "Postmark":
        return
    data = event.esp_event
    report = _report(data)
    if report is None:
        return
    status, code, reason = report
    metadata = data.get("Metadata") or {}
    ours = str(metadata.get("message_id", ""))
    events.take(
        StatusEvent(
            "postmark",
            str(data.get("MessageID") or ""),
            int(ours) if ours.isdigit() else None,
            status,
            code,
            reason,
            channel="email",
            recipient=str(data.get("Email") or data.get("Recipient") or ""),
        ),
        json.dumps(data, sort_keys=True).encode(),
    )


def _automatic(message):
    """An out-of-office or another machine's answer is not a customer's reply."""
    submitted = str(message.get("Auto-Submitted", "no")).strip().lower()
    precedence = str(message.get("Precedence", "")).strip().lower()
    return (
        submitted != "no"
        or precedence in ("auto_reply", "bulk", "junk")
        or bool(message.get("X-Autoreply"))
    )


def on_postmark_inbound(sender, event, esp_name, **kwargs):
    """anymail.signals.inbound receiver. Attachments are not kept."""
    if esp_name != "Postmark":
        return
    message = event.message
    sender_address = message.from_email.addr_spec if message.from_email else ""
    sender_address = sender_address or parseaddr(message.envelope_sender or "")[1]
    if not sender_address:
        return
    to = message.envelope_recipient or (message.to[0].addr_spec if message.to else "")
    text = message.stripped_text or message.text or ""
    event_id = str(event.event_id or "")
    events.take(
        InboundEvent(
            "postmark",
            event_id,
            "email",
            sender_address,
            to,
            subject=str(message.subject or "")[:200],
            body=text[:5000],
            automatic=_automatic(message),
        ),
        f"inbound:{event_id or json.dumps([sender_address, message.subject, text])}".encode(),
    )


anymail_tracking.connect(on_postmark_report, dispatch_uid="messaging.postmark_tracking")
anymail_inbound.connect(on_postmark_inbound, dispatch_uid="messaging.postmark_inbound")
