"""Asking for the password and the second code again, before a change that lifts a safeguard."""

from allauth.core import ratelimit
from allauth.mfa.models import Authenticator
from django import forms
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables
from unfold.widgets import UnfoldAdminPasswordWidget, UnfoldAdminTextInputWidget


@sensitive_variables("password", "code")
def confirm(request, password, code):
    """Raise unless `password` and `code` are the signed-in person's. Tries are limited."""
    user = request.user
    key = f"reauth-{user.pk}"
    if not ratelimit.consume(request, action="login_failed", key=key):
        raise ValidationError("Too many tries. Wait five minutes.")
    totp = Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).first()
    # The password first, so that a wrong one does not use up the code.
    if not (totp and user.check_password(password) and totp.wrap().validate_code(code)):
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
        if cleaned.get("password") and cleaned.get("code"):
            confirm(self.request, cleaned["password"], cleaned["code"])
        return cleaned
