from allauth.account.decorators import secure_admin_login
from django.contrib import admin
from django.http import Http404
from django.urls import include, path

from apps.accounts import views as accounts
from apps.consent import signup
from apps.core import views as core

# The admin's own password form is replaced by allauth's, with its limits and second code. A driver
# has no staff screens: every way to one ends at the driver's own page.
admin.site.login = accounts.drivers_elsewhere(secure_admin_login(admin.site.login))


def not_offered(request):
    raise Http404


urlpatterns = [
    path("healthz", core.healthz, name="healthz"),
    path("healthz/web", core.healthz_web, name="healthz_web"),
    path("healthz/backup", core.healthz_backup, name="healthz_backup"),
    # A person's address is their sign-in name: an Admin changes it on the user screen. allauth's
    # page for adding and swapping addresses would let anyone do it, so it is not offered.
    path("accounts/email/", not_offered, name="account_email"),
    path("accounts/2fa/skip/", accounts.skip_authenticator, name="skip_authenticator"),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
    path("chat/", include("apps.chat.urls")),
    path("portal/flows/", include("apps.flows.urls")),
    path("hooks/meta/messenger/", include("apps.messenger.urls")),
    path("hooks/", include("apps.leads.urls")),
    path("", include("apps.messaging.urls")),
    path("c/", include("apps.consent.urls")),
    path("offers", signup.offers, name="offers"),
    path("inspect/", include("apps.inspections.urls")),
]
