"""The driver's two steps: which machine, then what was seen."""

from datetime import timedelta

from django import forms
from django.utils import timezone

from . import services
from .models import AttachmentUnit, Inspection, Unit, serial_of

# A phone's clock may run a little ahead.
CLOCK_SLACK = timedelta(minutes=15)


class UnitChoice(forms.ModelChoiceField):
    def label_from_instance(self, unit):
        return f"#{unit.number} · {unit.equipment.name} · {unit.serial}"


class AttachmentChoice(forms.ModelMultipleChoiceField):
    def label_from_instance(self, unit):
        kind = f"{unit.attachment.name} · " if unit.attachment else ""
        return f"#{unit.number} · {kind}{unit.serial or 'serial not recorded'}"


class MachineForm(forms.ModelForm):
    """Step 1: the return call and what came back."""

    unit = UnitChoice(
        label="Machine (sticker number)",
        queryset=Unit.objects.none(),
        required=False,
        empty_label="Choose the machine",
    )
    attachments = AttachmentChoice(
        label="Attachments that came back",
        queryset=AttachmentUnit.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = Inspection
        fields = [
            "return_call",
            "contract",
            "unit",
            "unit_other",
            "attachments",
            "attachments_other",
            "attachments_missing",
        ]
        help_texts = {
            "return_call": "The Towbook call for the return.",
            "contract": "The PO # on the call, if you have it.",
            "unit_other": "Only if the machine is not in the list above. Then call dispatch.",
            "attachments_other": "It came back but is not above: its sticker number and type.",
            "attachments_missing": "One that went out and did not come back: number and type.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].queryset = Unit.objects.filter(active=True).select_related("equipment")
        self.fields["attachments"].queryset = AttachmentUnit.objects.filter(
            active=True
        ).select_related("attachment")
        self.fields["return_call"].widget.attrs.update(inputmode="numeric", autocomplete="off")
        self.fields["contract"].widget.attrs.update(autocomplete="off")  # may end in "-R"

    def clean_return_call(self):
        return self.cleaned_data["return_call"].strip().lstrip("#")

    def clean(self):
        data = super().clean()
        unit, other = data.get("unit"), (data.get("unit_other") or "").strip()
        if unit and other:
            self.add_error("unit_other", "Leave this empty when the machine is in the list.")
        elif not unit and not other and "unit" not in self.errors:
            self.add_error("unit", "Choose the machine, or type its sticker number below.")
        return data


CHECK_FIELDS = [
    "serial_seen",
    "unit_matches",
    "attachments_match",
    "fuel",
    "fuel_at_delivery",
    "meter_hours",
    "meter_at_delivery",
    "cleanliness",
    "cleanliness_note",
    "condition",
    "damage_note",
    "returned_at",
    "location",
    "notes",
]


class Text(forms.CharField):
    """A text box: browsers send a line break as two characters, and it counts as one."""

    def to_python(self, value):
        return super().to_python(value).replace("\r\n", "\n")


class DraftForm(forms.ModelForm):
    """Step 2 as it is typed: nothing is required, so that it can be saved at any time."""

    unit_matches = forms.ChoiceField(
        label="Do the sticker number and the serial plate match?",
        choices=Inspection.Match.choices,
        widget=forms.RadioSelect,
        required=False,
    )
    attachments_match = forms.ChoiceField(
        label="Do the attachments match the list?",
        choices=Inspection.Match.choices,
        widget=forms.RadioSelect,
        required=False,
    )
    fuel = forms.TypedChoiceField(
        label="Fuel gauge now",
        choices=Inspection.FUEL,
        widget=forms.RadioSelect,
        coerce=int,
        empty_value=None,
        required=False,
    )
    fuel_at_delivery = forms.TypedChoiceField(
        label="Fuel at delivery (optional)",
        choices=[("", "Not known"), *Inspection.FUEL],
        coerce=int,
        empty_value=None,
        required=False,
    )
    cleanliness = forms.ChoiceField(
        label="Cleanliness",
        choices=Inspection.Cleanliness.choices,
        widget=forms.RadioSelect,
        required=False,
    )
    condition = forms.ChoiceField(
        label="Condition",
        choices=Inspection.Condition.choices,
        widget=forms.RadioSelect,
        required=False,
    )
    returned_at = forms.DateTimeField(
        label="Date and time returned",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        required=False,
    )

    class Meta:
        model = Inspection
        fields = CHECK_FIELDS
        field_classes = {"damage_note": Text, "notes": Text}
        labels = {
            "serial_seen": "Serial number as the plate reads",
            "meter_hours": "Hour meter now",
            "meter_at_delivery": "Hour meter at delivery (optional)",
            "cleanliness_note": "What is dirty (optional)",
            "damage_note": "What is damaged, and where",
            "location": "Where it was returned",
            "notes": "Anything else (optional)",
        }
        widgets = {
            "serial_seen": forms.TextInput(
                attrs={"autocapitalize": "characters", "autocomplete": "off", "spellcheck": "false"}
            ),
            "meter_hours": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.1"}),
            "meter_at_delivery": forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.1"}),
            "location": forms.TextInput(attrs={"placeholder": "Yard, or the job-site address"}),
            "damage_note": forms.Textarea(attrs={"rows": 3}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_serial_seen(self):
        return serial_of(self.cleaned_data["serial_seen"])


class SubmitForm(DraftForm):
    """Step 2 when the driver submits: the team's return checklist, all of it."""

    REQUIRED = {
        "fuel": "Choose the fuel level.",
        "meter_hours": "Type the hour meter reading.",
        "cleanliness": "Say whether it is clean.",
        "condition": "Say whether there is damage.",
        "returned_at": "Say when it was returned.",
        "location": "Say where it was returned.",
    }

    def clean(self):
        data = super().clean()
        for name, message in self.REQUIRED.items():
            if data.get(name) in (None, "") and name not in self.errors:
                self.add_error(name, message)
        if not self.instance.unit_id:  # nothing to compare with: record what the plate says
            data["unit_matches"] = ""
            if not data.get("serial_seen"):
                self.add_error("serial_seen", "Type the serial number on the plate.")
        elif not data.get("unit_matches"):
            self.add_error(
                "unit_matches", "Say whether the sticker number and the serial plate match."
            )
        elif data["unit_matches"] == Inspection.Match.YES:
            data["serial_seen"] = ""
        elif not data.get("serial_seen"):
            self.add_error("serial_seen", "Type the serial number on the plate.")
        has_attachments = self.instance.attachments.exists()
        if has_attachments and not data.get("attachments_match"):
            self.add_error("attachments_match", "Say whether the attachments match.")
        damaged = data.get("condition") == Inspection.Condition.DAMAGE
        if damaged and not data.get("damage_note", "").strip():
            self.add_error("damage_note", "Describe the damage.")
        when = data.get("returned_at")
        if when and when > timezone.now() + CLOCK_SLACK:
            self.add_error("returned_at", "That time has not come yet.")
        now, before = data.get("meter_hours"), data.get("meter_at_delivery")
        if now is not None and before is not None and now < before:
            self.add_error("meter_hours", "This is below the reading at delivery. Check both.")
        if missing := services.missing_photos(
            self.instance,
            dirty=data.get("cleanliness") == Inspection.Cleanliness.DIRTY,
            damaged=damaged,
        ):
            self.add_error(None, "Photos still to take: " + ", ".join(missing) + ".")
        return data
