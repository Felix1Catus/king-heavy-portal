"""Forms of the contact screens."""

from django import forms
from django.core.exceptions import ValidationError
from django.forms import BaseInlineFormSet
from taggit.forms import TagWidget
from unfold.forms import ActionForm
from unfold.widgets import (
    UnfoldAdminSelectWidget,
    UnfoldAdminSingleDateWidget,
    UnfoldAdminTextInputWidget,
)

from .filters import UnknownFilter, filtered
from .models import Contact, Group


class UnfoldTagWidget(TagWidget, UnfoldAdminTextInputWidget):
    pass


class ContactForm(forms.ModelForm):
    class Meta:
        model = Contact
        fields = ["first_name", "last_name", "company", "source", "tags", "notes"]
        widgets = {"tags": UnfoldTagWidget}


class MethodFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        seen = set()
        for form in self.forms:
            data = getattr(form, "cleaned_data", {})
            if data.get("DELETE") or not data.get("value"):
                continue
            key = (form.instance.kind, form.instance.value)  # normalised by the model
            if key in seen:
                raise ValidationError("The same number or address is entered twice.")
            seen.add(key)


class ContactActionForm(ActionForm):
    """What "Add a tag" and "Add to a group" use, beside the action list."""

    tag = forms.CharField(
        label="",
        required=False,
        max_length=100,
        widget=UnfoldAdminTextInputWidget(attrs={"placeholder": "Tag", "aria-label": "Tag"}),
    )
    group = forms.ModelChoiceField(
        queryset=Group.objects.all(),
        label="",
        required=False,
        empty_label="Group",
        widget=UnfoldAdminSelectWidget(attrs={"aria-label": "Group"}),
    )


_EITHER = [("", "Either"), ("true", "Yes"), ("false", "No")]
# The saved filter of a group, one form field per name ContactFilter knows.
RULES = ("q", "source", "tag", "created_after", "created_before", "has_phone", "has_email")


class GroupForm(forms.ModelForm):
    q = forms.CharField(
        label="Name, company, phone or email", required=False, widget=UnfoldAdminTextInputWidget
    )
    source = forms.ChoiceField(
        required=False,
        choices=[("", "Any"), *Contact.Source.choices],
        widget=UnfoldAdminSelectWidget,
    )
    tag = forms.CharField(required=False, widget=UnfoldAdminTextInputWidget)
    created_after = forms.DateField(
        label="Added on or after", required=False, widget=UnfoldAdminSingleDateWidget
    )
    created_before = forms.DateField(
        label="Added on or before", required=False, widget=UnfoldAdminSingleDateWidget
    )
    has_phone = forms.ChoiceField(required=False, choices=_EITHER, widget=UnfoldAdminSelectWidget)
    has_email = forms.ChoiceField(required=False, choices=_EITHER, widget=UnfoldAdminSelectWidget)

    class Meta:
        model = Group
        fields = ["name", "members"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in RULES:
            if name in self.fields:
                self.initial[name] = self.instance.filter_params.get(name, "")

    def clean(self):
        cleaned = super().clean()
        params = {}
        for name in RULES:
            value = cleaned.get(name)
            if value not in (None, ""):
                params[name] = value.isoformat() if hasattr(value, "isoformat") else value
        if params:
            try:
                filtered(params, Contact.objects.none())
            except UnknownFilter as error:
                raise ValidationError(str(error)) from error
        self.instance.filter_params = params
        return cleaned
