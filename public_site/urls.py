from django.urls import path

from . import views

app_name = "public_site"

urlpatterns = [
    path("", views.home, name="home"),
    path("services/", views.services, name="services"),
    path("about/", views.about, name="about"),
    path("contact/", views.contact, name="contact"),
    path("request-appointment/", views.request_appointment, name="request_appointment"),
    path("request-received/", views.request_received, name="request_received"),
    path("book-appointment/", views.legacy_booking, name="legacy_booking"),
    path("book-appointment.html", views.legacy_booking),
    path("hospitals/", views.legacy_hospitals),
]
