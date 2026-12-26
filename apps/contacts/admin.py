"""Contact screens. Everyone sees contacts; Managers and Admins change and export them."""

from django.contrib import admin, messages
from django.db.models import Exists, OuterRef
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.http import urlencode
from django.utils.text import Truncator
from import_export.admin import ExportActionMixin
from import_export.formats.base_formats import CSV
from taggit.models import Tag
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.import_export.forms import ExportForm

from apps.consent.history import events_for, opt_outs_for
from apps.consent.models import ConsentState, Purpose, Suppression
from apps.core import activity
from apps.messaging.history import messages_for
from apps.messaging.inbound import replies_for

from .export import ContactResource
from .filters import group_contacts, search
from .forms import ContactActionForm, ContactForm, GroupForm, MethodForm, MethodFormSet
from .models import Contact, ContactMethod, Group
from .services import delete_method, save_method
from .views import AllowView, DoNotContactView, MergeView, OptInView


def _table(headings, rows):
    """A small read-only table. Every cell is escaped."""
    if not rows:
        return "Nothing yet."
    head = format_html_join("", "<th class='text-left pe-4'>{}</th>", ((h,) for h in headings))
    body = format_html_join(
        "",
        "<tr>{}</tr>",
        ((format_html_join("", "<td class='pe-4'>{}</td>", ((c,) for c in row)),) for row in rows),
    )
    return format_html("<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>", head, body)


def _offers_state():
    """Whether any of a contact's numbers or addresses said yes, was asked, or said stop."""

    def theirs(rows):
        own = ContactMethod.objects.filter(
            contact=OuterRef(OuterRef("pk")), value=OuterRef("address")
        )
        return Exists(rows.filter(Exists(own)))

    offers = ConsentState.objects.filter(purpose=Purpose.MARKETING)
    stops = Suppression.objects.filter(lifted_at=None).exclude(
        reason=Suppression.Reason.HARD_BOUNCE
    )
    return {
        "asked_to_stop": theirs(stops),
        "said_yes": theirs(offers.filter(status=ConsentState.Status.CONFIRMED)),
        "asked": theirs(offers.filter(status=ConsentState.Status.PENDING)),
    }


def _when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M %Z")


class MethodInline(TabularInline):
    model = ContactMethod
    form = MethodForm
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
    list_display = (
        "name",
        "company",
        "phone",
        "email",
        "tag_names",
        "source",
        "offers",
        "created_at",
    )
    list_filter = (
        "source",
        "tags",
        "groups",
        HasPhone,
        HasEmail,
        ("do_not_contact_at", admin.EmptyFieldListFilter),
    )
    search_fields = ("first_name", "last_name", "company", "methods__value")
    actions = ["add_tag", "add_to_group", "merge_selected", "do_not_contact_selected"]
    change_form_before_template = "admin/contacts/buttons.html"
    # Export: CSV only (xlsx would need openpyxl), with a byte order mark so that Excel reads it.
    resource_classes = [ContactResource]
    export_form_class = ExportForm
    to_encoding = "utf-8-sig"
    show_change_form_export = False
    change_form_template = None

    def get_queryset(self, request):
        # A merged contact is hidden everywhere: its keeper stands for it.
        shown = super().get_queryset(request).filter(merged_into=None)
        return shown.prefetch_related("methods", "tags").annotate(**_offers_state())

    def get_object(self, request, object_id, from_field=None):
        if request.method == "POST" and object_id.isdigit():
            # Held until the save commits: a merge or an opt-out waits, and then applies on top.
            Contact.objects.select_for_update().filter(pk=object_id).first()
        return super().get_object(request, object_id, from_field)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        if object_id.isdigit():
            merged = Contact.objects.filter(pk=object_id).exclude(merged_into=None)
            if kept := merged.values_list("merged_into", flat=True).first():
                return redirect("admin:contacts_contact_change", kept)
        return super().change_view(request, object_id, form_url, extra_context)

    def get_fields(self, request, obj=None):
        fields = ["first_name", "last_name", "company", "source", "tags", "notes"]
        if obj:
            fields += [
                "do_not_contact",
                "replies",
                "message_history",
                "consent_history",
                "opt_outs",
            ]
        return fields

    def get_readonly_fields(self, request, obj=None):
        if not obj:
            return []
        return ["do_not_contact", "replies", "message_history", "consent_history", "opt_outs"]

    def get_urls(self):
        do_not_contact = DoNotContactView.as_view(model_admin=self)
        allow = AllowView.as_view(model_admin=self)
        merge = MergeView.as_view(model_admin=self)
        opt_in = OptInView.as_view(model_admin=self)
        return [
            path(
                "<int:pk>/opt-in/",
                self.admin_site.admin_view(opt_in),
                name="contacts_contact_opt_in",
            ),
            path("merge/", self.admin_site.admin_view(merge), name="contacts_contact_merge"),
            path(
                "do-not-contact/",
                self.admin_site.admin_view(do_not_contact),
                name="contacts_contact_do_not_contact",
            ),
            path(
                "<int:pk>/allow/", self.admin_site.admin_view(allow), name="contacts_contact_allow"
            ),
            *super().get_urls(),
        ]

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

    def save_model(self, request, obj, form, change):
        if not change:
            obj.save()
            return
        # Only what was edited is written (see ContactForm). The rest of obj is as it was when the
        # request began, and a Do not contact or a merge saved since then must stand.
        edited = [f.name for f in obj._meta.concrete_fields if f.name in form.changed_data]
        obj.save(update_fields=[*edited, "updated_at"])

    def save_formset(self, request, form, formset, change):
        changed = formset.save(commit=False)
        for method in formset.deleted_objects:
            delete_method(method)
        for method in changed:
            save_method(method, actor=request.user)

    @admin.display(description="Do not contact")
    def do_not_contact(self, contact):
        if not contact.do_not_contact_at:
            return "No"
        who = contact.do_not_contact_by or "someone since removed"
        return f"Since {_when(contact.do_not_contact_at)}, by {who}"

    @admin.display(description="Replies from them")
    def replies(self, contact):
        rows = [
            (
                _when(row.received_at),
                row.from_address,
                format_html(
                    '<a class="underline" href="{}">{}</a>',
                    reverse("admin:messaging_inboundmessage_change", args=[row.pk]),
                    Truncator(row.body or row.subject or "(no words)").chars(120),
                ),
                row.get_keyword_display() if row.keyword else "Reply",
            )
            for row in replies_for(contact=contact)[:100]
        ]
        return _table(("Time", "From", "Message", "Kind"), rows)

    @admin.display(description="Messages")
    def message_history(self, contact):
        rows = [
            (
                _when(message.created_at),
                message.to_address,
                message.get_category_display(),
                Truncator(message.subject or message.body).chars(80),
                message.get_status_display(),
                message.reason or "-",
            )
            for message in messages_for(contact)[:100]
        ]
        return _table(("Time", "To", "Kind", "Message", "Status", "Why"), rows)

    @admin.display(description="Consent history")
    def consent_history(self, contact):
        rows = [
            (
                _when(event.occurred_at),
                event.address,
                event.get_purpose_display(),
                event.get_action_display(),
                event.get_source_display(),
                f"v{event.text.version}" if event.text else "-",
                {True: "ticked", False: "not ticked", None: "-"}[event.box_checked],
            )
            for event in events_for(contact)[:100]
        ]
        return _table(("Time", "Address", "For", "What", "From", "Wording", "Box"), rows)

    @admin.display(description="Opt-outs")
    def opt_outs(self, contact):
        rows = [
            (
                _when(row.created_at),
                row.address,
                row.get_reason_display(),
                row.get_scope_display(),
                f"Lifted {_when(row.lifted_at)}" if row.lifted_at else "In force",
            )
            for row in opt_outs_for(contact)
        ]
        return _table(("Since", "Address", "Why", "Stops", "Now"), rows)

    @admin.display(description="Offers")
    def offers(self, contact):
        if contact.do_not_contact_at:
            return "Do not contact"
        if contact.asked_to_stop:
            return "Asked us to stop"
        if contact.said_yes:
            return "Said yes"
        return "Asked, no answer yet" if contact.asked else "Not yet"

    @admin.action(description="Merge two contacts", permissions=["change"])
    def merge_selected(self, request, queryset):
        ids = list(queryset.values_list("pk", flat=True))
        if len(ids) != 2:
            self.message_user(request, "Choose two contacts to merge.", level=messages.ERROR)
            return None
        chosen = urlencode([("id", pk) for pk in ids])
        return redirect(f"{reverse('admin:contacts_contact_merge')}?{chosen}")

    @admin.action(description="Do not contact")
    def do_not_contact_selected(self, request, queryset):
        view = DoNotContactView(model_admin=self)
        view.setup(request)
        return view.render_to_response(view.get_context_data(contacts=queryset))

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
