"""Our own sign-in page actions; the rest of /accounts/ is django-allauth's."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.core import activity

from .middleware import must_set_up


@login_required
@require_POST
def skip_authenticator(request):
    """ "Skip for now": use the portal without an authenticator app. It can be set up later."""
    user = request.user
    # Only someone being sent to set one up: a Staff member promoted later is still asked.
    if must_set_up(user):
        user.skipped_authenticator_at = timezone.now()
        user.save(update_fields=["skipped_authenticator_at"])
        activity.log("authenticator.skipped", request=request, obj=user)
        messages.info(
            request,
            "You can set up an authenticator app later: Two-factor authentication, in your "
            "account menu.",
        )
    return redirect("admin:index")
