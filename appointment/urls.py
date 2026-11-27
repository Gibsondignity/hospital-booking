from django.urls import path

from . import views

app_name = "appointment"

urlpatterns = [
    path("requests/", views.appointment_request_list, name="request_list"),
    path("requests/<int:pk>/", views.appointment_request_detail, name="request_detail"),
    path("requests/<int:pk>/match/", views.appointment_request_match, name="request_match"),
    path("requests/<int:pk>/register/", views.appointment_request_register_patient, name="request_register_patient"),
    path("requests/<int:pk>/confirm/", views.appointment_request_convert, name="request_convert"),
    path("requests/<int:pk>/close/", views.appointment_request_close, name="request_close"),
    path("", views.appointment_list, name="list"),
    path("new/", views.appointment_create, name="create"),
    path("<int:pk>/status/", views.appointment_status, name="status"),
    path("<int:pk>/check-in/", views.appointment_check_in, name="check_in"),
]
