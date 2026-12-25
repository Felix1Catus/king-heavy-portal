from allauth.mfa.utils import is_mfa_enabled
from django.conf import settings
from django.shortcuts import redirect

from .roles import needs_second_code


def SecondCodeMiddleware(get_response):
    """Send the owner, Admins and Managers without an authenticator app to set one up.

    All of /accounts/ is exempt: allauth asks for the password again before the set-up page, so a
    narrower exemption would loop.
    """

    def middleware(request):
        user = request.user
        if (
            user.is_authenticated
            and not request.path_info.startswith(("/accounts/", settings.STATIC_URL))
            and needs_second_code(user)
            and not is_mfa_enabled(user)
        ):
            return redirect("mfa_activate_totp")
        return get_response(request)

    return middleware
