"""Forms of the import screens."""

from pathlib import PurePath

from django import forms
from unfold.widgets import UnfoldAdminFileFieldWidget, UnfoldAdminSelectWidget

from . import read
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
            read.check_size(upload.read())
        except read.Unreadable as error:
            raise forms.ValidationError(str(error)) from error
        upload.seek(0)
        return upload
