from django.urls import path

from . import google_ads

app_name = "hooks"

urlpatterns = [path("google-ads/lead-form/", google_ads.lead_form, name="google_ads_lead_form")]
