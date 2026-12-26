from django.urls import path

from . import views

app_name = "inspections"

urlpatterns = [
    path("", views.home, name="home"),
    path("new/", views.new, name="new"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/machine/", views.machine, name="machine"),
    path("<int:pk>/save/", views.save, name="save"),
    path("<int:pk>/photos/", views.photos, name="photos"),
    path("photo/<int:photo_id>/", views.photo, name="photo"),
]
