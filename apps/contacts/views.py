"""The Do not contact pages, routed by ContactAdmin."""

from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import FormView, TemplateView
from unfold.views import UnfoldModelAdminViewMixin
from unfold.widgets import UnfoldAdminTextInputWidget

from apps.consent.services import CannotLift

from . import services
from .models import Contact


class DoNotContactView(UnfoldModelAdminViewMixin, TemplateView):
    """Anyone who may see a contact may honour a "no": GET asks, POST does it."""

    title = "Do not contact"
    permission_required = "contacts.view_contact"
    template_name = "admin/contacts/do_not_contact.html"

    def chosen(self):
        ids = [value for value in self.request.GET.getlist("id") if value.isdigit()]
        return Contact.objects.filter(pk__in=ids).prefetch_related("methods")

    def get_context_data(self, **kwargs):
        return super().get_context_data(contacts=self.chosen(), **kwargs)

    def post(self, request, *args, **kwargs):
        chosen = list(self.chosen())
        for contact in chosen:
            services.do_not_contact(contact, request.user)
        messages.success(request, f"{len(chosen)} contact(s) marked Do not contact.")
        if len(chosen) == 1:
            return redirect("admin:contacts_contact_change", chosen[0].pk)
        return redirect("admin:contacts_contact_changelist")


class LiftForm(forms.Form):
    note = forms.CharField(
        label="Why may this person be contacted again?",
        max_length=500,
        widget=UnfoldAdminTextInputWidget,
    )


class AllowView(UnfoldModelAdminViewMixin, FormView):
    title = "Lift Do not contact"
    permission_required = "accounts.manage_settings"
    template_name = "admin/contacts/allow.html"
    form_class = LiftForm

    def contact(self):
        return get_object_or_404(Contact, pk=self.kwargs["pk"])

    def get_context_data(self, **kwargs):
        return super().get_context_data(contact=self.contact(), **kwargs)

    def form_valid(self, form):
        contact = self.contact()
        try:
            services.lift_do_not_contact(contact, self.request.user, form.cleaned_data["note"])
        except CannotLift as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        return redirect("admin:contacts_contact_change", contact.pk)
