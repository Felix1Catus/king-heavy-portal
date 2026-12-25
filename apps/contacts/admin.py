"""Contact screens. Everyone sees contacts; Managers and Admins change and export them."""

from django.contrib import admin, messages
from import_export.admin import ExportActionMixin
from import_export.formats.base_formats import CSV
from taggit.models import Tag
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.import_export.forms import ExportForm

from apps.core import activity

from .export import ContactResource
from .filters import group_contacts, search
from .forms import ContactActionForm, ContactForm, GroupForm, MethodFormSet
from .models import Contact, ContactMethod, Group
from .services import delete_method, save_method


class MethodInline(TabularInline):
    model = ContactMethod
    formset = MethodFormSet
    fields = ("kind", "value", "is_primary", "status")
    readonly_fields = ("is_primary", "status")
    extra = 0


class HasKind(admin.SimpleListFilter):
    def lookups(self, request, model_admin):
        return [("yes", "Yes"), ("no", "No")]

    def queryset(self, request, queryset):
        if self.value() not in ("yes", "no"):
            return queryset
        found = ContactMethod.objects.filter(kind=self.kind).values("contact_id")
        if self.value() == "yes":
            return queryset.filter(pk__in=found)
        return queryset.exclude(pk__in=found)


class HasPhone(HasKind):
    title = "has a phone"
    parameter_name = "has_phone"
    kind = ContactMethod.Kind.PHONE


class HasEmail(HasKind):
    title = "has an email"
    parameter_name = "has_email"
    kind = ContactMethod.Kind.EMAIL


@admin.register(Contact)
class ContactAdmin(ExportActionMixin, ModelAdmin):
    form = ContactForm
    action_form = ContactActionForm
    inlines = [MethodInline]
    fields = ("first_name", "last_name", "company", "source", "tags", "notes")
    list_display = ("name", "company", "phone", "email", "tag_names", "source", "created_at")
    list_filter = ("source", "tags", "groups", HasPhone, HasEmail)
    search_fields = ("first_name", "last_name", "company", "methods__value")
    actions = ["add_tag", "add_to_group"]
    # Export: CSV only (xlsx would need openpyxl), with a byte order mark so that Excel reads it.
    resource_classes = [ContactResource]
    export_form_class = ExportForm
    to_encoding = "utf-8-sig"
    show_change_form_export = False
    change_form_template = None

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("methods", "tags")

    def get_search_results(self, request, queryset, search_term):
        return search(queryset, search_term), False

    def get_export_formats(self):
        return [CSV]

    def has_export_permission(self, request):
        # A copy of every contact: for those who may bring them in, not for Staff.
        return request.user.has_perm("accounts.run_import")

    def get_export_data(self, file_format, request, queryset, **kwargs):
        data = super().get_export_data(file_format, request, queryset, **kwargs)
        activity.log("contacts.exported", request=request, count=queryset.count())
        return data

    def save_formset(self, request, form, formset, change):
        changed = formset.save(commit=False)
        for method in formset.deleted_objects:
            delete_method(method)
        for method in changed:
            save_method(method)

    @admin.display(description="Name", ordering="last_name")
    def name(self, contact):
        return str(contact)

    def _primary(self, contact, kind):
        return next(
            (m.value for m in contact.methods.all() if m.kind == kind and m.is_primary), "-"
        )

    @admin.display(description="Phone")
    def phone(self, contact):
        return self._primary(contact, ContactMethod.Kind.PHONE)

    @admin.display(description="Email")
    def email(self, contact):
        return self._primary(contact, ContactMethod.Kind.EMAIL)

    @admin.display(description="Tags")
    def tag_names(self, contact):
        return ", ".join(sorted(tag.name for tag in contact.tags.all())) or "-"

    @admin.action(description="Add a tag", permissions=["change"])
    def add_tag(self, request, queryset):
        tag = request.POST.get("tag", "").strip()
        if not tag:
            self.message_user(request, "Type the tag first.", level=messages.ERROR)
            return
        for contact in queryset:
            contact.tags.add(tag)
        self.message_user(request, f"Tagged {len(queryset)} contact(s).")

    @admin.action(description="Add to a group", permissions=["change"])
    def add_to_group(self, request, queryset):
        chosen = request.POST.get("group", "")
        group = Group.objects.filter(pk=chosen).first() if chosen.isdigit() else None
        if group is None:
            self.message_user(request, "Choose the group first.", level=messages.ERROR)
            return
        group.members.add(*queryset)
        self.message_user(request, f"Added {len(queryset)} contact(s) to {group}.")


@admin.register(Group)
class GroupAdmin(ModelAdmin):
    form = GroupForm
    list_display = ("name", "people")
    search_fields = ("name",)
    autocomplete_fields = ("members",)
    fieldsets = (
        (None, {"fields": ("name", "members")}),
        (
            "Saved filter",
            {
                "description": "Everyone who matches all of these is in the group too.",
                "fields": (
                    "q",
                    "source",
                    "tag",
                    "created_after",
                    "created_before",
                    "has_phone",
                    "has_email",
                ),
            },
        ),
    )

    @admin.display(description="People")
    def people(self, group):
        return group_contacts(group).count()


admin.site.unregister(Tag)


@admin.register(Tag)
class TagAdmin(ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)
    fields = ("name",)  # the slug is made from the name when the tag is first saved
