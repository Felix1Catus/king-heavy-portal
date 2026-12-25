"""The two changes that need the password and the second code again: test list and test mode."""

from django import forms
from unfold.widgets import UnfoldBooleanSwitchWidget

from apps.accounts.reauth import ReauthForm

from .models import TestAddress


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
