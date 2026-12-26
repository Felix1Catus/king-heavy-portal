from django.urls import path

from . import webhook

app_name = "messenger"

urlpatterns = [path("", webhook.webhook, name="webhook")]
