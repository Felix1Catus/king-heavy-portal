from django.urls import path

from . import views

app_name = "chat"

urlpatterns = [
    path("widget.js", views.widget, name="widget"),
    path("frame", views.frame, name="frame"),
    path("start", views.start, name="start"),
    path("resume", views.resume, name="resume"),
    path("event", views.event, name="event"),
    path("health", views.health, name="health"),
    path("test", views.test_page, name="test"),
]
