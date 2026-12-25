"""The user screens' forms: email instead of username, and the mobile number normalised."""

from django import forms
from unfold.forms import AdminPasswordChangeForm
from unfold.forms import UserChangeForm as UnfoldUserChangeForm
from unfold.forms import UserCreationForm as UnfoldUserCreationForm
from unfold.widgets import UnfoldAdminTextInputWidget

from apps.core.normalize import phone, textable

from .models import User

__all__ = ["AdminPasswordChangeForm", "UserChangeForm", "UserCreationForm"]


def _mobile_field():
    return forms.CharField(
        label="Mobile",
        required=False,
        widget=UnfoldAdminTextInputWidget,
        help_text="Texted only once the date of the written agreement is filled in.",
    )


class _NormalisedMobile:
    def clean_mobile(self):
        typed = self.cleaned_data["mobile"]
        if not typed:
            return ""
        number = phone(typed)
        if number is None or number.extension or not textable(number.e164):
            raise forms.ValidationError("Enter a US mobile number, without an extension.")
        return number.e164


class UserChangeForm(_NormalisedMobile, UnfoldUserChangeForm):
    mobile = _mobile_field()

    class Meta:
        model = User
        fields = "__all__"
        field_classes = {}


class UserCreationForm(_NormalisedMobile, UnfoldUserCreationForm):
    mobile = _mobile_field()

    class Meta:
        model = User
        fields = ("email",)
        field_classes = {}
