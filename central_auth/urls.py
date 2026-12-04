from django.urls import path

from . import views

app_name = "central_auth"

urlpatterns = [
    path("csrf/", views.csrf, name="csrf"),
    path("start/", views.start, name="start"),
    path("link/start/", views.link_start, name="link_start"),
    path("callback/", views.callback, name="callback"),
    path("complete/", views.complete, name="complete"),
]
