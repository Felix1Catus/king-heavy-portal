"""The Do not contact and merge pages, routed by ContactAdmin."""

from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import FormView, TemplateView
from unfold.views import UnfoldModelAdminViewMixin
from unfold.widgets import UnfoldAdminRadioSelectWidget, UnfoldAdminTextInputWidget

from apps.consent.services import CannotLift

from . import services
from .models import Contact


class DoNotContactView(UnfoldModelAdminViewMixin, TemplateView):
    """Anyone who may see a contact may honour a "no": GET asks, POST does it.

    The list's action shows the same page without going to it: the ids of a few hundred people
    make an address longer than the server takes.
    """

    title = "Do not contact"
    permission_required = "contacts.view_contact"
    template_name = "admin/contacts/do_not_contact.html"

    def chosen(self):
        # The form sends all ids in one field: Django caps the number of fields of a form.
        posted = self.request.POST.get("ids")
        given = self.request.GET.getlist("id") if posted is None else posted.split(",")
        ids = [value for value in given if value.isdigit()]
        return Contact.objects.filter(pk__in=ids).prefetch_related("methods")

    def get_context_data(self, contacts=None, **kwargs):
        contacts = self.chosen() if contacts is None else contacts
        ids = ",".join(str(contact.pk) for contact in contacts)
        return super().get_context_data(contacts=contacts, ids=ids, **kwargs)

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
        return get_object_or_404(Contact, pk=self.kwargs["pk"], merged_into=None)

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


class MergeForm(forms.Form):
    keep = forms.ChoiceField(label="Which one is kept?", widget=UnfoldAdminRadioSelectWidget)

    def __init__(self, *args, pair, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["keep"].choices = [
            (str(contact.pk), f"{contact}, added {contact.created_at:%Y-%m-%d}") for contact in pair
        ]


class MergeView(UnfoldModelAdminViewMixin, FormView):
    title = "Merge contacts"
    permission_required = "contacts.change_contact"
    template_name = "admin/contacts/merge.html"
    form_class = MergeForm

    def pair(self):
        """The two contacts named in the address, or nothing."""
        ids = [value for value in self.request.GET.getlist("id") if value.isdigit()]
        found = list(
            Contact.objects.filter(pk__in=ids, merged_into=None)
            .prefetch_related("methods", "tags", "groups")
            .order_by("pk")
        )
        return found if len(found) == 2 else []

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "pair": self.pair()}

    def get_context_data(self, **kwargs):
        return super().get_context_data(pair=self.pair(), **kwargs)

    def form_valid(self, form):
        pair = {str(contact.pk): contact for contact in self.pair()}
        winner = pair.pop(form.cleaned_data["keep"])
        (loser,) = pair.values()
        try:
            winner = services.merge(winner, loser, self.request.user)
        except services.CannotMerge as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        messages.success(self.request, f"Merged into {winner}.")
        return redirect("admin:contacts_contact_change", winner.pk)
