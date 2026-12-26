"""Google Ads lead form webhook.

https://developers.google.com/google-ads/webhook/docs/implementation

Google posts each submitted form as JSON with the key typed into the form's settings. It may
post the same lead twice (`lead_id` is the same). 200 means taken; a 4xx is not sent again and a
5xx is. The posted data is never logged.
"""

import hmac
import json
import logging

from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from apps.catalog.models import ZipCode
from apps.core import normalize, secrets
from apps.core.models import Secret

from .matching import match_contact
from .models import Lead
from .tasks import defer_alert

log = logging.getLogger(__name__)

MAX_BODY = 64 * 1024  # the proxy has the same cap
TEST_REASON = "Google Ads test lead"
TEST_FLAG = "test_lead"  # in tracking: stays whatever staff later mark, so it never counts
NAME = ("FULL_NAME", "FIRST_NAME", "LAST_NAME")
PHONES = ("PHONE_NUMBER", "WORK_PHONE")
EMAILS = ("EMAIL", "WORK_EMAIL")


def _text(value, most=500):
    return str(value if value is not None else "").replace("\x00", "").strip()[:most]


def _refuse(status, message):
    return JsonResponse({"message": message}, status=status)


@csrf_exempt
@require_POST
@never_cache
@sensitive_variables()
def lead_form(request):
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY:
            return HttpResponse(status=413)
        data = json.loads(request.body)
    except (ValueError, RecursionError):  # bad JSON, bad UTF-8, or nested too deeply
        return _refuse(400, "The body is not JSON.")
    if not isinstance(data, dict):
        return _refuse(400, "The body is not a JSON object.")
    key = secrets.get(Secret.Name.GOOGLE_ADS_KEY)
    if not key:
        # Sent again later, by which time the key may have been saved.
        log.warning("Google Ads lead form: no key saved, so a post was answered 503")
        response = _refuse(503, "No key has been saved in the portal yet.")
        # Anyone can post here: without this each one would mail an error to the admins.
        response._has_been_logged = True
        return response
    given = str(data.get("google_key") or "")
    if not hmac.compare_digest(given.encode("utf-8", "replace"), key.strip().encode()):
        return _refuse(401, "Wrong google_key.")
    lead_id = _text(data.get("lead_id"), 200)
    if not lead_id:
        return _refuse(400, "lead_id is missing.")
    _save(data, lead_id)
    return JsonResponse({})


@sensitive_variables()
def _save(data, lead_id):
    """One lead per lead_id. It and its alert job are committed together."""
    known = Lead.objects.filter(source=Lead.Source.GOOGLE_ADS_FORM, external_id=lead_id)
    if known.exists():
        return
    try:
        with transaction.atomic():
            _create(data, lead_id)
    except IntegrityError:
        if not known.exists():  # not the same lead arriving twice at once
            raise


@sensitive_variables()
def _create(data, lead_id):
    columns, extra = {}, []
    rows = data.get("user_column_data")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        column, value = _text(row.get("column_id"), 100), _text(row.get("string_value"))
        if not value:
            continue
        if column in (*NAME, *PHONES, *EMAILS, "POSTAL_CODE"):
            columns[column] = value
        else:
            extra.append(f"{_text(row.get('column_name'), 100) or column}: {value}")

    full = columns.get("FULL_NAME") or " ".join(
        columns[c] for c in ("FIRST_NAME", "LAST_NAME") if c in columns
    )
    phone, email = "", ""
    for typed in (columns[c] for c in PHONES if c in columns):
        number = normalize.phone(typed)
        if number and not phone:
            phone = number.e164
        else:
            extra.append(f"Phone as typed: {typed}")
    for typed in (columns[c] for c in EMAILS if c in columns):
        address = normalize.email(typed)
        if address and not email:
            email = address
        else:
            extra.append(f"Email as typed: {typed}")
    if not (phone or email):
        # Never lose a lead: keep whatever was typed, even if it cannot be read.
        typed = next((columns[c] for c in (*PHONES, *EMAILS) if c in columns), "")
        phone = typed[:32] or "not given"

    now = timezone.now()
    lead = Lead(
        source=Lead.Source.GOOGLE_ADS_FORM,
        external_id=lead_id,
        name=full[:100],
        phone=phone,
        email=email[:254],
        complete=True,
        completed_at=now,
        tracking={
            name: _text(data.get(field), 200)
            for name, field in (
                ("gclid", "gcl_id"),
                ("campaign_id", "campaign_id"),
                ("form_id", "form_id"),
                ("adgroup_id", "adgroup_id"),
                ("creative_id", "creative_id"),
            )
            if data.get(field)
        },
    )
    zip_code = columns.get("POSTAL_CODE", "")[:5]
    if len(zip_code) == 5 and zip_code.isdigit():
        lead.zip = zip_code
        # Nothing is "outside our list" before a list is loaded.
        known = ZipCode.objects.all()
        lead.zip_unknown = known.exists() and not known.filter(zip=zip_code).exists()
    elif zip_code:
        extra.append(f"ZIP as typed: {columns['POSTAL_CODE']}")
    lead.job_notes = "\n".join(extra)[:4000]

    if data.get("is_test") is True:
        # Google's "Send test data": kept so it can be seen to arrive, but nobody is chased.
        lead.name = f"TEST {lead.name}".strip()[:100]
        lead.tracking[TEST_FLAG] = True
        lead.status, lead.loss_reason = Lead.Status.LOST, TEST_REASON
        lead.alert_queued_at = now
        lead.save()
        return
    lead.contact_id = match_contact(phone, email)
    lead.save()
    defer_alert(lead.pk)
