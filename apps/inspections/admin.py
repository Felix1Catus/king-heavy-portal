"""The office's list of returns, and the equipment register."""

from django.contrib import admin
from django.shortcuts import redirect
from django.utils import timezone
from unfold.admin import ModelAdmin

from . import services
from .models import AttachmentUnit, Inspection, Unit
from .views import as_id


@admin.register(Inspection)
class InspectionAdmin(ModelAdmin):
    """A submitted inspection is evidence: nobody edits one. Opening it shows its own page."""

    list_display = ("return_call", "machine", "returned", "driver", "status", "look_at")
    list_display_links = ("return_call", "machine")
    list_filter = ("status", "unit__equipment")
    list_select_related = ("driver", "unit__equipment")
    search_fields = ("return_call", "contract", "unit__serial", "unit_other", "driver__email")

    @admin.display(description="Machine")
    def machine(self, inspection):
        return inspection.unit_label

    @admin.display(description="Returned", ordering="returned_at")
    def returned(self, inspection):
        if not inspection.returned_at:
            return "-"
        when = timezone.localtime(inspection.returned_at, services.business_zone())
        return when.strftime("%b %d, %Y %H:%M")

    @admin.display(description="Check first")
    def look_at(self, inspection):
        if not inspection.submitted:
            return "-"
        return "; ".join(services.concerns(inspection)) or "Nothing reported"

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser

    def add_view(self, request, form_url="", extra_context=None):
        return redirect("inspections:new")

    def change_view(self, request, object_id, form_url="", extra_context=None):
        return redirect("inspections:detail", as_id(object_id) or 0)


class Register(ModelAdmin):
    """Admins keep the registers. A unit that left the fleet is switched off, not deleted."""

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(Unit)
class UnitAdmin(Register):
    list_display = ("number", "equipment", "serial", "active")
    list_filter = ("equipment", "active")
    list_select_related = ("equipment",)
    search_fields = ("serial",)


@admin.register(AttachmentUnit)
class AttachmentUnitAdmin(Register):
    list_display = ("number", "attachment", "serial", "active")
    list_filter = ("attachment", "active")
    list_select_related = ("attachment",)
    search_fields = ("serial",)
