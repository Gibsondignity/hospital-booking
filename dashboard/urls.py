from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.dashboard, name="home"),
    path("settings/messaging-security/", views.messaging_security_settings, name="messaging_security_settings"),
    path("settings/messaging-security/edit/", views.messaging_security_settings_edit, name="messaging_security_settings_edit"),
]
