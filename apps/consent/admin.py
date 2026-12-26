"""Consent screens: wording an Admin publishes, the history, and opt-outs to add or lift."""

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.urls import path
from django.views.decorators.http import require_POST
from django.views.generic import FormView
from unfold.admin import ModelAdmin
from unfold.views import UnfoldModelAdminViewMixin
from unfold.widgets import UnfoldAdminTextInputWidget

from . import services
from .models import ConsentEvent, ConsentText, Suppression


def _is_admin(request):
    return request.user.has_perm("accounts.manage_settings")


@admin.register(ConsentText)
class ConsentTextAdmin(ModelAdmin):
    list_display = ("__str__", "published_at", "published_by")
    list_filter = ("key",)
    list_select_related = ("published_by",)
    actions = ["publish_selected"]
    change_form_before_template = "admin/consent/publish_button.html"

    def get_fields(self, request, obj=None):
        return (
            ["key", "version", "body", "published_at", "published_by"] if obj else ["key", "body"]
        )

    def get_readonly_fields(self, request, obj=None):
        # The version counts up within its box, so neither changes later.
        return ["key", "version", "published_at", "published_by"] if obj else []

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.published_at:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.published_at:
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        # It would not ask about each row, and a published one stays.
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def has_publish_permission(self, request):
        return _is_admin(request)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        context = {**(extra_context or {}), "can_publish": self.has_publish_permission(request)}
        return super().change_view(request, object_id, form_url, context)

    def get_urls(self):
        return [
            path(
                "<int:pk>/publish/",
                self.admin_site.admin_view(require_POST(self.publish_one)),
                name="consent_consenttext_publish",
            ),
            *super().get_urls(),
        ]

    def publish_one(self, request, pk):
        """The button on the wording's own page."""
        if not self.has_publish_permission(request):
            raise PermissionDenied
        wording = get_object_or_404(ConsentText, pk=pk)
        back = redirect("admin:consent_consenttext_change", pk)
        # The button posts the page's form: words changed but not saved must not be dropped.
        typed = request.POST.get("body")
        if typed is not None and typed.replace("\r\n", "\n") != wording.body.replace("\r\n", "\n"):
            self.message_user(request, "You changed the words. Press Save first.", messages.ERROR)
            return back
        try:
            services.publish(wording, request.user)
        except services.NotPublishable as error:
            self.message_user(request, str(error), level=messages.ERROR)
        else:
            self.message_user(request, f"Published {wording}.")
        return back

    @admin.action(description="Publish the selected wording", permissions=["publish"])
    def publish_selected(self, request, queryset):
        for wording in queryset.order_by("key", "version"):
            try:
                services.publish(wording, request.user)
            except services.NotPublishable as error:
                self.message_user(request, str(error), level=messages.ERROR)
            else:
                self.message_user(request, f"Published {wording}.")


class ReadOnlyAdmin(ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ConsentEvent)
class ConsentEventAdmin(ReadOnlyAdmin):
    list_display = ("occurred_at", "address", "channel", "purpose", "action", "source", "text")
    list_filter = ("channel", "purpose", "action", "source")
    list_select_related = ("text",)
    search_fields = ("address",)


class SuppressionForm(forms.ModelForm):
    """An opt-out heard on the phone or read in a letter: every message to the address stops."""

    class Meta:
        model = Suppression
        fields = ["channel", "address", "detail"]


@admin.register(Suppression)
class SuppressionAdmin(ModelAdmin):
    form = SuppressionForm
    list_display = ("address", "channel", "reason", "scope", "created_at", "lifted_at")
    list_filter = ("channel", "reason", ("lifted_at", admin.EmptyFieldListFilter))
    search_fields = ("address",)
    change_form_before_template = "admin/consent/lift_link.html"

    def get_fields(self, request, obj=None):
        if obj is None:
            return ["channel", "address", "detail"]
        return [
            "channel",
            "address",
            "scope",
            "reason",
            "detail",
            "created_at",
            "created_by",
            "lifted_at",
            "lifted_by",
            "lift_reason",
        ]

    def has_change_permission(self, request, obj=None):
        return False  # lifted on its own page, never edited

    def has_delete_permission(self, request, obj=None):
        return False

    def change_view(self, request, object_id, form_url="", extra_context=None):
        row = self.get_object(request, object_id)
        can_lift = bool(
            row
            and not row.lifted_at
            and _is_admin(request)
            and services.Source.STAFF in services.LIFTED_BY[row.reason]
        )
        return super().change_view(
            request, object_id, form_url, {**(extra_context or {}), "can_lift": can_lift}
        )

    def save_model(self, request, obj, form, change):
        if change:
            raise PermissionDenied
        row = services.withdraw(
            obj.channel,
            obj.address,
            Suppression.Reason.MANUAL,
            Suppression.Scope.ALL,
            services.Source.STAFF,
            actor=request.user,
            detail=obj.detail,
        )
        obj.pk, obj.created_at, obj._state.adding = row.pk, row.created_at, False

    def get_urls(self):
        view = LiftView.as_view(model_admin=self)
        return [
            path(
                "<int:pk>/lift/",
                self.admin_site.admin_view(view),
                name="consent_suppression_lift",
            ),
            *super().get_urls(),
        ]


class LiftForm(forms.Form):
    note = forms.CharField(
        label="Why may this address be written to again?",
        max_length=500,
        widget=UnfoldAdminTextInputWidget,
    )


class LiftView(UnfoldModelAdminViewMixin, FormView):
    title = "Lift an opt-out"
    permission_required = "accounts.manage_settings"
    template_name = "admin/consent/lift.html"
    form_class = LiftForm

    def row(self):
        return get_object_or_404(Suppression, pk=self.kwargs["pk"])

    def get_context_data(self, **kwargs):
        return super().get_context_data(row=self.row(), **kwargs)

    def form_valid(self, form):
        try:
            services.lift(
                self.row(),
                services.Source.STAFF,
                actor=self.request.user,
                note=form.cleaned_data["note"],
            )
        except services.CannotLift as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        return redirect("admin:consent_suppression_changelist")
