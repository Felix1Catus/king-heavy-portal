from django.urls import path

from . import views

app_name = "flows"

urlpatterns = [
    path("<int:flow_id>/edit", views.edit, name="edit"),
    path("<int:flow_id>/state", views.state, name="state"),
    path("<int:flow_id>/change", views.change, name="change"),
    path("<int:flow_id>/ping", views.ping, name="ping"),
    path("<int:flow_id>/publish", views.publish, name="publish"),
    path("<int:flow_id>/discard", views.discard, name="discard"),
    path("<int:flow_id>/versions", views.versions, name="versions"),
    path("<int:flow_id>/versions/<int:number>/restore", views.restore, name="restore"),
    path("<int:flow_id>/test", views.test_chat, name="test"),
    path("<int:flow_id>/test/event", views.test_event, name="test_event"),
]
