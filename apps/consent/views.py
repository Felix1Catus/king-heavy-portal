"""/c/<token>: the confirm link of an offers email. GET shows a button, only the POST confirms,
because mail scanners open links.
"""

from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.core import activity

from . import confirmations, services
from .models import ConsentState, Purpose


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def confirm(request, token):
    event = confirmations.event_for(token)
    outcome = "expired"
    if event:
        done = None
        if request.method == "POST":
            done = services.confirm(
                event.channel,
                event.address,
                services.Source.EMAIL_LINK,
                ip=activity.client_ip(request),
                user_agent=request.headers.get("User-Agent", ""),
            )
        state = ConsentState.objects.filter(
            channel=event.channel, address=event.address, purpose=Purpose.MARKETING
        ).first()
        if done or (state and state.status == ConsentState.Status.CONFIRMED):
            outcome = "confirmed"
        elif state and state.status == ConsentState.Status.PENDING and state.confirm_sent_at:
            outcome = "ask"
    response = render(request, "consent/confirm.html", {"outcome": outcome})
    # Not "no-referrer": the browser would then post the button with "Origin: null", which the
    # forged-request check refuses. This still tells no other site the link.
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex"
    return response
