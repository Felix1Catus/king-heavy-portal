"""Forms of the settings screens. Those for the test list and test mode ask who you are again."""

from django import forms
from unfold.widgets import UnfoldAdminPasswordWidget, UnfoldBooleanSwitchWidget

from apps.accounts.reauth import ReauthForm, require_authenticator

from .models import Secret, TestAddress


class SecretForm(forms.ModelForm):
    """Write only: the stored key is never put into the page."""

    value = forms.CharField(
        label="Key",
        widget=UnfoldAdminPasswordWidget(attrs={"autocomplete": "new-password"}),
        help_text="Paste the whole key. It is stored encrypted and cannot be shown again.",
    )

    class Meta:
        model = Secret
        fields = ["name"]

    def clean(self):
        require_authenticator(self.request.user)  # no code is asked, but the app must be there
        return super().clean()


class TestAddressForm(ReauthForm, forms.ModelForm):
    class Meta:
        model = TestAddress
        fields = ["channel", "address", "label"]


class TestModeForm(ReauthForm):
    test_mode = forms.BooleanField(
        label="Test mode: send only to the test list",
        required=False,
        widget=UnfoldBooleanSwitchWidget,
    )
    field_order = ["test_mode", "password", "code"]
