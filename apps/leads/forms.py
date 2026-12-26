"""The lead form."""

from apps.contacts.forms import ShownValuesForm

from .models import Lead

# A date is posted in two boxes and attachments as many values: not comparable as one.
_NOT_COMPARED = ("start_at", "end_at", "follow_up_at", "attachments")


class LeadForm(ShownValuesForm):
    """A chat or a colleague may change a lead while its page is open. LeadAdmin.save_model
    writes only what was typed, so their change is not put back.
    """

    class Meta:
        model = Lead
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in _NOT_COMPARED:
            if name in self.fields:
                self.fields[name].show_hidden_initial = False

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("status") != Lead.Status.LOST and "loss_reason" in self.fields:
            cleaned["loss_reason"] = ""
        if self.instance.pk and "attachments" not in self.changed_data:
            cleaned.pop("attachments", None)
        return cleaned
