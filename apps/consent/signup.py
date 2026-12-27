"""/offers: the public sign-up page for offers, for a QR code at the counter or a link in a staff
email (task D11). A tick here sends one confirmation; only YES or the link makes it count.

The answer is the same whatever we already know about the address, so the page tells a stranger
nothing about who our customers are.
"""

from django.conf import settings
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.chat import limits, turnstile
from apps.core import activity, normalize
from apps.core.models import Channel, SiteSettings

from . import services
from .models import ConsentText, Purpose

HONEYPOT = "company_url"  # a field no person sees; only a bot fills it in
BOXES = {Channel.SMS: ConsentText.Key.SMS_MARKETING, Channel.EMAIL: ConsentText.Key.EMAIL_MARKETING}
CSP = (
    "default-src 'none'; script-src https://challenges.cloudflare.com; "
    "frame-src https://challenges.cloudflare.com; style-src 'self'; img-src 'self' data:; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def wordings():
    """{channel: published wording} of the offers boxes that can be shown now."""
    available = {
        Channel.SMS: services.offers_sms_available,
        Channel.EMAIL: services.offers_email_available,
    }
    found = {}
    for channel, key in BOXES.items():
        latest = ConsentText.objects.filter(key=key, published_at__isnull=False)
        wording = latest.order_by("-version").first()
        if wording and available[channel]():
            found[channel] = wording
    return found


def missing():
    """{channel: what still has to be done before anyone can be asked to get offers that way}, in
    plain words for staff. A channel that is ready is not named."""
    site = SiteSettings.load()
    needs = {Channel.SMS: [], Channel.EMAIL: []}
    for channel, key in BOXES.items():
        if not ConsentText.objects.filter(key=key, published_at__isnull=False).exists():
            needs[channel].append(f'publish the wording "{key.label}" under Consent wording')
    if not site.twilio_service_marketing:
        needs[Channel.SMS].append(
            "type the Twilio messaging service for offers under Connect your accounts"
        )
    if not site.marketing_sms_enabled:
        needs[Channel.SMS].append("switch on marketing texts in Company settings")
    if not services.offers_email_available():
        needs[Channel.EMAIL].append("save the Postmark key and a sender email")
    return {channel: found for channel, found in needs.items() if found}


def _clean(typed):
    """PostgreSQL refuses a NUL character anywhere."""
    return typed.replace("\x00", "")


def _read(post, shown):
    """(typed values, [(channel, address)] ticked, errors)."""
    values = {
        name: " ".join(_clean(post.get(name, "")).split())[:100]
        for name in ("first_name", "last_name", "phone", "email")
    }
    values["sms_box"], values["email_box"] = "sms_box" in post, "email_box" in post
    ticked, errors = [], []
    if Channel.SMS in shown and values["sms_box"]:
        number = normalize.phone(values["phone"])
        if number and not number.extension and normalize.textable(number.e164):
            ticked.append((Channel.SMS, number.e164))
        else:
            errors.append("Enter a US mobile number to get offers by text.")
    if Channel.EMAIL in shown and values["email_box"]:
        if address := normalize.email(values["email"]):
            ticked.append((Channel.EMAIL, address))
        else:
            errors.append("Enter your email address to get offers by email.")
    if not (values["sms_box"] or values["email_box"]):
        errors.append("Tick a box to say how you want to get offers.")
    return values, ticked, errors


def _request(request, values, ticked):
    ip = activity.client_ip(request)
    for channel, address in ticked:
        other = next(([c, a] for c, a in ticked if c != channel), None)
        services.request(
            channel,
            address,
            Purpose.MARKETING,
            services.Source.SIGNUP_PAGE,
            (BOXES[channel], _clean(request.POST.get(f"{channel}_version", ""))),
            True,
            ip=ip,
            user_agent=request.headers.get("User-Agent", ""),
            page_url=request.build_absolute_uri(),
            evidence={
                "first_name": values["first_name"],
                "last_name": values["last_name"],
                "other": other,
            },
        )


def _too_many(ip):
    key = f"chat.offers.{limits.address_key(ip)}"  # the chat's purge clears these too
    return limits.over(key, 600, settings.CHAT_STARTS_PER_10_MIN) or limits.over(
        key, 86400, settings.CHAT_STARTS_PER_DAY
    )


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def offers(request):
    shown = wordings()
    values, errors, done = {}, [], None
    if request.method == "POST" and shown:
        values, ticked, errors = _read(request.POST, shown)
        ip = activity.client_ip(request)
        if request.POST.get(HONEYPOT):
            errors = ["That did not go through. Please call us."]
        elif not errors and _too_many(ip):
            errors = ["That was a lot of tries. Please wait a few minutes, or call us."]
        elif not errors and not turnstile.passed(request.POST.get("cf-turnstile-response", ""), ip):
            errors = ["We could not check your browser. Please try again, or call us."]
        if not errors:
            _request(request, values, ticked)
            done = {str(channel) for channel, _ in ticked}
    site = SiteSettings.load()
    key = turnstile.site_key()
    context = {
        "company": site.legal_name or "King Heavy Equipment",
        "site": site,
        "sms": shown.get(Channel.SMS),
        "email": shown.get(Channel.EMAIL),
        "values": values,
        "errors": errors,
        "done": done,
        "honeypot": HONEYPOT,
        "turnstile_key": key,
        "turnstile_js": turnstile.SCRIPT,
        "turnstile_action": settings.TURNSTILE_ACTION,
    }
    response = render(request, "consent/offers.html", context)
    if key:
        response["Content-Security-Policy"] = CSP
    return response
