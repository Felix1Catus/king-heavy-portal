"""Template screens. System and visitor templates are an Admin's alone (backend.md section 2)."""

from django.contrib import admin
from unfold.admin import ModelAdmin

from apps.core.models import Channel

from .models import Template
from .segments import encoding, segments


@admin.register(Template)
class TemplateAdmin(ModelAdmin):
    list_display = ("name", "channel", "category", "system_key", "length", "updated_at")
    list_filter = ("channel", "category")
    search_fields = ("name", "subject", "body")
    fields = (
        "name",
        "system_key",
        "channel",
        "category",
        "subject",
        "body",
        "length",
        "updated_at",
        "updated_by",
    )

    def _is_admin(self, request):
        return request.user.has_perm("accounts.manage_settings")

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.admin_only and not self._is_admin(request):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (obj.system_key or obj.admin_only and not self._is_admin(request)):
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        # "Delete selected" asks about no template in particular, so it would skip the rules above.
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def get_readonly_fields(self, request, obj=None):
        fields = ["system_key", "length", "updated_at", "updated_by"]
        if obj is not None and obj.system_key:
            fields += ["channel", "category"]  # the portal relies on both
        return fields

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "category":
            allowed = [Template.Category.MARKETING]
            if self._is_admin(request):
                allowed.append(Template.Category.VISITOR)
            kwargs["choices"] = [(value, value.label) for value in allowed]
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    @admin.display(description="Text length")
    def length(self, template):
        if template.pk is None or template.channel != Channel.SMS:
            return "-"
        return (
            f"{segments(template.body)} segment(s), {encoding(template.body)}, "
            "before fields are filled in"
        )

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
