"""The page that signs in to Towbook and starts a read, routed by ImportBatchAdmin."""

from allauth.core import ratelimit
from django.conf import settings
from django.core.cache import cache
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.generic import FormView
from unfold.views import UnfoldModelAdminViewMixin

from apps.core import activity
from apps.imports.models import ImportBatch, TowbookPull

from . import client, fake, pull
from .forms import TowbookForm


@method_decorator(sensitive_post_parameters(), name="dispatch")
class TowbookView(UnfoldModelAdminViewMixin, FormView):
    title = "Import from Towbook"
    permission_required = "accounts.run_import"
    template_name = "admin/imports/towbook.html"
    form_class = TowbookForm

    @staticmethod
    def practice():
        return settings.PROVIDER_TOWBOOK != "live"

    def get_form_kwargs(self):
        return super().get_form_kwargs() | {"practice": self.practice()}

    def get_context_data(self, **kwargs):
        return super().get_context_data(practice=self.practice(), **kwargs)

    def refuse(self, form, why):
        form.add_error(None, why)
        return self.form_invalid(form)

    @method_decorator(sensitive_variables())
    def form_valid(self, form):
        user = self.request.user
        waiting = TowbookPull.objects.filter(
            batch__uploaded_by=user, batch__status=ImportBatch.Status.UPLOADED
        ).exclude(session=b"")
        if waiting.exists():
            return self.refuse(
                form, "A read from Towbook is already under way. It is under Past imports."
            )
        underway = f"towbook-sign-in-{user.pk}"
        if not cache.add(underway, True, 60):  # the button pressed twice
            return self.refuse(
                form, "A sign-in is already under way. Look under Past imports in a moment."
            )
        try:
            return self.sign_in(form)
        finally:
            cache.delete(underway)

    def may_try(self, username):
        """Count a try at signing in to Towbook, unless there have been too many.

        Towbook may lock an account that is tried too often. Tries are counted for the person here
        and for the Towbook username, apart from the portal's own sign-in limits, and a try that
        succeeds counts too.
        """
        keys = (f"user:{self.request.user.pk}", f"name:{username.strip().casefold()}")

        def allowed(**how):
            return all(
                ratelimit.consume(self.request, action="towbook_sign_in", key=key, **how)
                for key in keys
            )

        # Looked at first: a press that is turned away for one of the two uses up neither.
        return allowed(dry_run=True) and allowed()

    @method_decorator(sensitive_variables())
    def sign_in(self, form):
        data = form.cleaned_data
        if self.practice():  # the stand-in takes any login, and there is no account to protect
            username, password = fake.ANY_LOGIN
        else:
            username, password = data["username"], data["password"]
            if not self.may_try(username):
                return self.refuse(form, "Too many tries. Wait a while before trying again.")
        try:
            session = client.sign_in(username, password, pull.transport())
        except client.TowbookError as error:
            activity.log("import.towbook_refused", request=self.request)
            return self.refuse(form, str(error))
        batch = pull.start(
            self.request, session, data["date_from"], data["date_to"], data["rentals_only"]
        )
        return redirect("admin:imports_importbatch_change", batch.pk)
