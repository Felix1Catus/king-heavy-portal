from allauth.mfa.utils import is_mfa_enabled
from django.conf import settings
from django.shortcuts import redirect

from .roles import needs_second_code


def must_set_up(user):
    """Whether this signed-in person is still to be sent to set up an authenticator app."""
    return (
        needs_second_code(user) and not user.skipped_authenticator_at and not is_mfa_enabled(user)
    )


def SecondCodeMiddleware(get_response):
    """Send the owner, Admins and Managers without an authenticator app to set one up.

    Each may skip it once and for all (views.skip_authenticator).

    All of /accounts/ is exempt: allauth asks for the password again before the set-up page, so a
    narrower exemption would loop.
    """

    def middleware(request):
        user = request.user
        if (
            user.is_authenticated
            and not request.path_info.startswith(("/accounts/", settings.STATIC_URL))
            and must_set_up(user)
        ):
            return redirect("mfa_activate_totp")
        return get_response(request)

    return middleware
