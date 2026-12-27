"""The sign-in form of the Towbook import."""

from datetime import date, timedelta

from django import forms
from django.utils import timezone
from unfold.widgets import (
    UnfoldAdminPasswordWidget,
    UnfoldAdminTextInputWidget,
    UnfoldBooleanWidget,
)

LONGEST = timedelta(days=3 * 366)


class _DayInput(UnfoldAdminTextInputWidget):
    input_type = "date"


def _year_start():
    return date(timezone.localdate().year - 1, 1, 1)


class TowbookForm(forms.Form):
    username = forms.CharField(
        label="Towbook username",
        max_length=150,
        widget=UnfoldAdminTextInputWidget(attrs={"autocomplete": "off", "autocapitalize": "none"}),
    )
    password = forms.CharField(
        label="Towbook password",
        max_length=200,
        strip=False,
        widget=UnfoldAdminPasswordWidget(attrs={"autocomplete": "new-password"}),
    )
    date_from = forms.DateField(label="Calls from", widget=_DayInput, initial=_year_start)
    date_to = forms.DateField(label="Calls to", widget=_DayInput, initial=timezone.localdate)
    rentals_only = forms.BooleanField(
        label="Only heavy-equipment rentals",
        help_text=(
            "Leave unticked to bring in every customer, motor club and cancelled calls included, "
            "each tagged by kind. Tick to bring in rentals only, told apart as the Towbook Reports "
            "extension does it."
        ),
        required=False,
        widget=UnfoldBooleanWidget,
    )

    def __init__(self, *args, practice=False, **kwargs):
        super().__init__(*args, **kwargs)
        if practice:  # nothing goes to Towbook, so no one is asked for their login
            del self.fields["username"], self.fields["password"]

    def clean(self):
        data = super().clean()
        date_from, date_to = data.get("date_from"), data.get("date_to")
        if date_from and date_to:
            if date_from > date_to:
                self.add_error("date_to", "This date is before the first one.")
            elif date_to - date_from > LONGEST:
                self.add_error("date_from", "Read at most three years at a time.")
        return data
