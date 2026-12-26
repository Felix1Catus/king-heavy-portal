"""The list of imports. Adding one is the upload page; opening one is its next step."""

from django.contrib import admin
from django.urls import path
from unfold.admin import ModelAdmin

from .models import ImportBatch
from .towbook.views import TowbookView
from .views import BatchView, ConflictsView, UploadView


@admin.register(ImportBatch)
class ImportBatchAdmin(ModelAdmin):
    """For those with accounts.run_import: Managers, Admins and the owner."""

    list_display = ("file_name", "ts", "uploaded_by", "status")
    list_display_links = ("file_name",)
    list_filter = ("status",)
    list_select_related = ("uploaded_by",)
    list_before_template = "admin/imports/conflicts_link.html"

    def get_urls(self):
        conflicts = ConflictsView.as_view(model_admin=self)
        towbook = TowbookView.as_view(model_admin=self)
        return [
            path(
                "towbook/", self.admin_site.admin_view(towbook), name="imports_importbatch_towbook"
            ),
            path(
                "conflicts/",
                self.admin_site.admin_view(conflicts),
                name="imports_importbatch_conflicts",
            ),
            *super().get_urls(),
        ]

    def _allowed(self, request):
        return request.user.has_perm("accounts.run_import")

    def has_module_permission(self, request):
        return self._allowed(request)

    def has_view_permission(self, request, obj=None):
        return self._allowed(request)

    def has_add_permission(self, request):
        return self._allowed(request)

    def has_change_permission(self, request, obj=None):
        return self._allowed(request)

    def has_delete_permission(self, request, obj=None):
        return False  # the record of what was imported stays

    def add_view(self, request, form_url="", extra_context=None):
        return UploadView.as_view(model_admin=self)(request)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        return BatchView.as_view(model_admin=self)(request, pk=object_id)
