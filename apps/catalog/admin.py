"""Catalog screens, for Admins (the plan's "every setting")."""

from django.contrib import admin
from unfold.admin import ModelAdmin
from unfold.widgets import UnfoldAdminCheckboxSelectMultipleWidget

from .models import Attachment, DeliveryZone, Equipment, Price, ZipCode


class CodedAdmin(ModelAdmin):
    def get_readonly_fields(self, request, obj=None):
        return ["code"] if obj else []  # flows and leads name it by its code


@admin.register(Equipment)
class EquipmentAdmin(CodedAdmin):
    list_display = ("name", "code", "kind", "takes", "units", "active", "sort")
    list_filter = ("active",)
    search_fields = ("name", "code")

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("attachments")

    @admin.display(description="Attachments it takes")
    def takes(self, equipment):
        return ", ".join(attachment.name for attachment in equipment.attachments.all())

    def formfield_for_manytomany(self, db_field, request=None, **kwargs):
        if db_field.name == "attachments":
            kwargs["widget"] = UnfoldAdminCheckboxSelectMultipleWidget
        return super().formfield_for_manytomany(db_field, request=request, **kwargs)


@admin.register(Attachment)
class AttachmentAdmin(CodedAdmin):
    list_display = ("name", "code", "active")
    search_fields = ("name", "code")


@admin.register(Price)
class PriceAdmin(ModelAdmin):
    list_display = ("target", "unit", "amount", "show_in_chat")
    list_filter = ("show_in_chat",)
    list_select_related = ("equipment", "attachment")

    @admin.display(description="For")
    def target(self, price):
        return price.equipment or price.attachment


@admin.register(DeliveryZone)
class DeliveryZoneAdmin(ModelAdmin):
    list_display = ("name", "fee_min", "fee_max", "show_in_chat")
    search_fields = ("name",)


@admin.register(ZipCode)
class ZipCodeAdmin(ModelAdmin):
    list_display = ("zip", "city", "state", "zone")
    list_filter = ("state", "zone")
    list_select_related = ("zone",)
    search_fields = ("zip", "city")
    list_before_template = "admin/catalog/geonames_credit.html"

    def get_readonly_fields(self, request, obj=None):
        return ["zip", "city", "state"] if obj else []
