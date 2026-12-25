"""The real URLs and one more, to show that test_roles.py notices a page nobody declared."""

from django.http import HttpResponse
from django.urls import path

from config.urls import urlpatterns as real

urlpatterns = [path("somewhere-new/", lambda request: HttpResponse()), *real]
