from allauth.account.decorators import secure_admin_login
from django.contrib import admin
from django.urls import include, path

from apps.core import views as core

# The admin's own password form is replaced by allauth's, with its limits and second code.
admin.site.login = secure_admin_login(admin.site.login)

urlpatterns = [
    path("healthz", core.healthz, name="healthz"),
    path("healthz/web", core.healthz_web, name="healthz_web"),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
]
