"""The page that signs in to Towbook and starts a read, routed by ImportBatchAdmin."""

from allauth.core import ratelimit
from django.conf import settings
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.generic import FormView
from unfold.views import UnfoldModelAdminViewMixin

from apps.core import activity

from . import client, pull
from .forms import TowbookForm


@method_decorator(sensitive_post_parameters(), name="dispatch")
class TowbookView(UnfoldModelAdminViewMixin, FormView):
    title = "Import from Towbook"
    permission_required = "accounts.run_import"
    template_name = "admin/imports/towbook.html"
    form_class = TowbookForm

    def get_context_data(self, **kwargs):
        return super().get_context_data(practice=settings.PROVIDER_TOWBOOK != "live", **kwargs)

    @method_decorator(sensitive_variables())
    def form_valid(self, form):
        data = form.cleaned_data
        # Towbook may lock an account that is tried too often, so tries are limited here first.
        key = f"towbook-{self.request.user.pk}"
        if not ratelimit.consume(self.request, action="login_failed", key=key):
            form.add_error(None, "Too many tries. Wait five minutes.")
            return self.form_invalid(form)
        try:
            session = client.sign_in(data["username"], data["password"], pull.transport())
        except client.TowbookError as error:
            activity.log("import.towbook_refused", request=self.request)
            form.add_error(None, str(error))
            return self.form_invalid(form)
        ratelimit.clear(self.request, action="login_failed", key=key)
        batch = pull.start(
            self.request, session, data["date_from"], data["date_to"], data["rentals_only"]
        )
        return redirect("admin:imports_importbatch_change", batch.pk)
