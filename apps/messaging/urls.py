"""The providers' webhooks."""

from django.urls import path

from . import webhooks

urlpatterns = [
    path("hooks/twilio/inbound/", webhooks.twilio_inbound, name="twilio_inbound"),
    path("hooks/twilio/status/", webhooks.twilio_status_report, name="twilio_status"),
    # Only Postmark's two of anymail's many webhook addresses.
    path("anymail/postmark/tracking/", webhooks.postmark_tracking, name="postmark_tracking"),
    path("anymail/postmark/inbound/", webhooks.postmark_inbound, name="postmark_inbound"),
]
