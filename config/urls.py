from django.contrib import admin
from django.urls import path

from apps.core import views as core

urlpatterns = [
    path("healthz", core.healthz, name="healthz"),
    path("healthz/web", core.healthz_web, name="healthz_web"),
    path("admin/", admin.site.urls),
]
