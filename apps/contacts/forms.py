"""Forms of the contact screens."""

from django import forms
from django.core.exceptions import ValidationError
from django.forms import BaseInlineFormSet
from taggit.forms import TagField, TagWidget
from taggit.utils import edit_string_for_tags, parse_tags
from unfold.forms import ActionForm
from unfold.widgets import (
    UnfoldAdminSelectWidget,
    UnfoldAdminSingleDateWidget,
    UnfoldAdminTextInputWidget,
)

from apps.core import normalize

from .filters import UnknownFilter, filtered
from .models import Contact, Group


class UnfoldTagWidget(TagWidget, UnfoldAdminTextInputWidget):
    pass


def _lines(text):
    """Every line break as LF. A page's reader and a browser's post turn a lone CR into one too."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _tags_in_box(text):
    """The tags a text box holding `text` would send. It keeps no line break."""
    return parse_tags(text.replace("\r", "").replace("\n", ""))


class SeenTagField(TagField):
    """taggit's field, able to carry the tags the page was shown with in a hidden input."""

    def prepare_value(self, value):
        if value is None or isinstance(value, str):
            return value
        return edit_string_for_tags(value)

    def has_changed(self, initial_value, data_value):
        if isinstance(initial_value, str):  # from the hidden input
            return _tags_in_box(initial_value) != _tags_in_box(data_value or "")
        return super().has_changed(initial_value, data_value)


STALE = (
    "This was changed since this page was opened, so nothing was saved. "
    "Reload the page and make your change again."
)


class ShownValuesForm(forms.ModelForm):
    """A form on a page that may have been open for a while. Each field of a stored record carries,
    in a hidden input, the value it was shown with. So only what was typed counts as edited, and
    what somebody else changed meanwhile is neither put back nor written over without a word.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            for name, field in self.fields.items():
                # Off only for a post that leaves the value out: then it is compared with now.
                sent = self.add_initial_prefix(name) in self.data
                field.show_hidden_initial = sent or not self.is_bound

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk:
            for name in self.changed_data:
                if self.changed_by_others(name):
                    self.add_error(name, STALE)
        return cleaned

    def changed_by_others(self, name):
        """The stored value is no longer what the page showed, nor what was typed over it."""
        if not self.instance.pk or not self.fields[name].show_hidden_initial:
            return False
        shown = self._as_compared(name, self.data.get(self.add_initial_prefix(name)))
        typed = self._as_compared(name, self.data.get(self.add_prefix(name)))
        return self._as_compared(name, self.initial.get(name)) not in (shown, typed)

    @staticmethod
    def _as_compared(name, value):
        """A value as posted or as stored, in one shape."""
        return _lines(str("" if value is None else value)).strip()


class ContactForm(ShownValuesForm):
    """The contact's own fields and tags. ContactAdmin.save_model writes only what was typed."""

    class Meta:
        model = Contact
        fields = ["first_name", "last_name", "company", "source", "tags", "notes"]
        widgets = {"tags": UnfoldTagWidget}
        field_classes = {"tags": SeenTagField}

    def clean_notes(self):
        return _lines(self.cleaned_data["notes"])  # browsers send CR LF

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk and "tags" not in self.changed_data:
            cleaned.pop("tags", None)  # or save_m2m would put back the tags the page was shown with
        return cleaned

    @staticmethod
    def _as_compared(name, value):
        if name != "tags":
            return ShownValuesForm._as_compared(name, value)
        if value is not None and not isinstance(value, str):
            # Stored tags as the box shows them: a quote or a line break does not survive it.
            value = edit_string_for_tags(value)
        return _tags_in_box(value or "")


class MethodForm(ShownValuesForm):
    """One phone or email row of the contact page."""

    @staticmethod
    def _as_compared(name, value):
        """A number or address typed another way is the stored one: Save pressed twice."""
        text = ShownValuesForm._as_compared(name, value)
        if name != "value":
            return text
        number = normalize.phone(text)
        return number.e164 if number else normalize.email(text) or text

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk:
            for name, field in self.fields.items():
                if field.show_hidden_initial and name not in self.changed_data:
                    cleaned[name] = self.initial[name]  # the row is checked as it now is
        return cleaned


class MethodFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        seen = set()
        for form in self.forms:
            data = getattr(form, "cleaned_data", {})
            if data.get("DELETE"):
                # Django drops the errors of a row ticked for removal, so it is asked again here.
                if any(form.changed_by_others(name) for name in form.fields if name != "DELETE"):
                    raise ValidationError(STALE)
                continue
            if not data.get("value"):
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
