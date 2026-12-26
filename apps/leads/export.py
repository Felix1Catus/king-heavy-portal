"""The CSV of leads a Manager or Admin downloads."""

from django.utils import timezone
from import_export import fields, resources

from apps.consent.models import ConsentText
from apps.contacts.export import safe_cell

from .history import boxes_for
from .models import Lead

_TIMES = ("converted_at", "created_at", "first_contacted_at", "follow_up_at", "start_at", "end_at")
_CHOICES = ("source", "status", "fulfilment")


def _when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M %Z") if moment else ""


class LeadResource(resources.ModelResource):
    machine = fields.Field(column_name="machine")
    attachments = fields.Field(column_name="attachments")
    assigned_to = fields.Field(column_name="assigned_to")
    notes = fields.Field(column_name="notes")
    converted_by = fields.Field(column_name="converted_by")

    class Meta:
        model = Lead
        fields = export_order = (
            "id",
            "created_at",
            "name",
            "phone",
            "email",
            "source",
            "status",
            "loss_reason",
            "rental_amount",
            "converted_at",
            "converted_by",
            "first_contacted_at",
            "wants_person",
            "complete",
            "machine",
            "attachments",
            "operator",
            "fulfilment",
            "zip",
            "start_at",
            "end_at",
            "job_notes",
            "assigned_to",
            "follow_up_at",
            "contract_number",
            "page_url",
            "tracking",
            "notes",
        )

    def get_export_headers(self, *args, **kwargs):
        headers = super().get_export_headers(*args, **kwargs)
        for key in ConsentText.Key.values:
            headers += [f"{key}_box", f"{key}_version", f"{key}_time"]
        return headers

    def export_resource(self, instance, *args, **kwargs):
        row = super().export_resource(instance, *args, **kwargs)
        boxes = boxes_for(instance)
        for key in ConsentText.Key:
            if event := boxes.get(key):
                ticked = "ticked" if event.box_checked else "not ticked"
                row += [ticked, event.text.version, _when(event.occurred_at)]
            else:
                row += ["", "", ""]
        return row

    def export_field(self, field, instance, **kwargs):
        name = field.attribute
        if name in _TIMES:
            return _when(getattr(instance, name))
        if name in _CHOICES:
            return getattr(instance, f"get_{name}_display")()
        if name == "tracking":
            return safe_cell("; ".join(f"{k}={v}" for k, v in instance.tracking.items()))
        return safe_cell(super().export_field(field, instance, **kwargs))

    def dehydrate_machine(self, lead):
        return lead.equipment.name if lead.equipment else ""

    def dehydrate_attachments(self, lead):
        return ", ".join(attachment.name for attachment in lead.attachments.all())

    def dehydrate_assigned_to(self, lead):
        return str(lead.assigned_to) if lead.assigned_to else ""

    def dehydrate_converted_by(self, lead):
        return str(lead.converted_by) if lead.converted_by else ""

    def dehydrate_notes(self, lead):
        return "\n".join(f"{_when(note.ts)}: {note.body}" for note in lead.notes.all())
