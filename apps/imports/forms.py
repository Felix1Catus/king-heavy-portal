"""Forms of the import screens."""

from pathlib import PurePath

from django import forms
from unfold.widgets import (
    UnfoldAdminCheckboxSelectMultipleWidget,
    UnfoldAdminFileFieldWidget,
    UnfoldAdminIntegerFieldWidget,
    UnfoldAdminSelectWidget,
    UnfoldBooleanWidget,
)

from . import mapping, read
from .models import SOURCES


class UploadForm(forms.Form):
    file = forms.FileField(
        label="Spreadsheet",
        help_text="A .csv, .xlsx or .xls file, up to 10 MB and 50,000 rows.",
        widget=UnfoldAdminFileFieldWidget,
    )
    source = forms.ChoiceField(
        label="Where it comes from", choices=SOURCES, widget=UnfoldAdminSelectWidget
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if PurePath(upload.name).suffix.lower() not in read.EXTENSIONS:
            raise forms.ValidationError("Choose a .csv, .xlsx or .xls file.")
        if upload.size > read.MAX_BYTES:  # before it is read into memory
            raise forms.ValidationError("The file is over 10 MB.")
        try:
            read.check_size(upload.read(), upload.name)
        except read.Unreadable as error:
            raise forms.ValidationError(str(error)) from error
        upload.seek(0)
        return upload


class SheetForm(forms.Form):
    """Which sheet, and which row holds the headings."""

    sheet = forms.TypedChoiceField(label="Sheet", coerce=int, widget=UnfoldAdminSelectWidget)
    header_row = forms.IntegerField(
        label="Row with the headings",
        min_value=1,
        max_value=read.HEADER_SEARCH,
        widget=UnfoldAdminIntegerFieldWidget,
    )

    def __init__(self, *args, sheets, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sheet"].choices = list(enumerate(sheets))
        if len(sheets) == 1:
            self.fields["sheet"].widget = forms.HiddenInput()


class MappingForm(forms.Form):
    """What each column is, and which rows are rentals. `sheet` is a services.Sheet."""

    headings = forms.CharField(widget=forms.HiddenInput)  # which headings were shown
    rule_all = forms.BooleanField(
        label="Every row is a rental customer", required=False, widget=UnfoldBooleanWidget
    )
    rule_column = forms.ChoiceField(
        label="Or the column that says which rows are rentals",
        required=False,
        widget=UnfoldAdminSelectWidget,
    )
    rule_values = forms.MultipleChoiceField(
        label="The values that are rentals",
        required=False,
        widget=UnfoldAdminCheckboxSelectMultipleWidget,
        error_messages={"invalid_choice": "Show the values of this column, then tick them."},
    )

    def __init__(self, *args, sheet, everyone=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.sheet = sheet
        self.everyone = everyone  # a Towbook read that was asked for every customer
        if everyone:
            self.fields["rule_all"].label = "Every row"
            self.fields["rule_column"].label = "Or only the rows with certain values in a column"
            self.fields["rule_values"].label = "The values to bring in"
        self.initial["headings"] = sheet.signature
        for index, name in enumerate(sheet.names):
            self.fields[f"column_{index}"] = forms.ChoiceField(
                label=name,
                choices=mapping.TARGETS,
                required=False,
                disabled=sheet.locked[index],  # a posted value is ignored
                widget=UnfoldAdminSelectWidget(attrs={"aria-label": name}),
            )
        never = zip(sheet.names, sheet.locked, strict=True)
        open_names = [name for name, locked in never if not locked]
        self.fields["rule_column"].choices = [
            ("", "Choose a column"),
            *((name.casefold(), name) for name in open_names),
        ]
        chosen = self["rule_column"].value()
        self.values = sheet.values.get(chosen)  # never of a locked column
        self.fields["rule_values"].choices = [
            (key, f"{written[:100] or '(empty)'} ({count} row{'' if count == 1 else 's'})")
            for key, written, count in self.values or []
        ]
        self.too_many = chosen in sheet.values and self.values is None

    def columns(self):
        """(heading, is it locked, its first values, its field) for the page."""
        for index, name in enumerate(self.sheet.names):
            yield name, self.sheet.locked[index], self.sheet.samples[index], self[f"column_{index}"]

    def clean(self):
        data = super().clean()
        columns = {
            name.casefold(): mapping.IGNORE
            if self.sheet.locked[index]
            else data.get(f"column_{index}") or mapping.IGNORE
            for index, name in enumerate(self.sheet.names)
        }
        if not mapping.REACHING.intersection(columns.values()):
            self.add_error(None, "Choose a column that holds a phone number or an email address.")
        column, values = data.get("rule_column"), data.get("rule_values")
        rules = None
        if data.get("rule_all"):
            if column:
                self.add_error(None, "Tick “every row” or choose a column, not both.")
            rules = {"all": True}
        elif not column:
            self.add_error(
                None,
                "Say which rows are rentals: choose a column and tick its rental values, "
                "or tick that every row is one.",
            )
        elif self.too_many:
            self.add_error("rule_column", "This column has too many different values.")
        elif values:
            rules = {"column": column, "values": values}
        elif not self.has_error("rule_values"):
            self.add_error(None, "Tick the values that are rentals.")
        data["columns"], data["rules"] = columns, rules
        return data
