"""Asking for the password and the second code again, before a change that lifts a safeguard."""

from allauth.core import ratelimit
from allauth.mfa.models import Authenticator
from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.debug import sensitive_variables
from unfold.widgets import UnfoldAdminPasswordWidget, UnfoldAdminTextInputWidget


def require_authenticator(user):
    """The person's authenticator app, or an error saying where to set one up."""
    totp = Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).first()
    if not totp:
        raise ValidationError(
            format_html(
                'This change needs an authenticator app. <a href="{}">Set one up</a>, '
                "then try again.",
                reverse("mfa_activate_totp"),
            )
        )
    return totp


@sensitive_variables("password", "code")
def confirm(request, password, code):
    """Raise unless `password` and `code` are the signed-in person's. Tries are limited."""
    user = request.user
    totp = require_authenticator(user)
    key = f"reauth-{user.pk}"
    if not ratelimit.consume(request, action="login_failed", key=key):
        raise ValidationError("Too many tries. Wait five minutes.")
    # The password first, so that a wrong one does not use up the code.
    if not (user.check_password(password) and totp.wrap().validate_code(code)):
        raise ValidationError("The password or the code is not right.")
    ratelimit.clear(request, action="login_failed", key=key)


class ReauthForm(forms.Form):
    """Adds `password` and `code`, and is not valid unless both are right. Needs `request`."""

    password = forms.CharField(
        label="Your password", strip=False, widget=UnfoldAdminPasswordWidget()
    )
    code = forms.CharField(
        label="Code from your authenticator app",
        widget=UnfoldAdminTextInputWidget(
            attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}
        ),
    )

    @sensitive_variables()
    def clean(self):
        cleaned = super().clean()
        # Said even when the code box is left empty: without an app there is no code to type.
        require_authenticator(self.request.user)
        if cleaned.get("password") and cleaned.get("code"):
            confirm(self.request, cleaned["password"], cleaned["code"])
        return cleaned
