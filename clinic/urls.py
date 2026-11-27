from django.urls import path

from . import views

app_name = "clinic"

urlpatterns = [
    path("arkesel/delivery-report/", views.arkesel_delivery_report, name="arkesel_delivery_report"),
    path("sms/", views.sms_history, name="sms_history"),
    path("sms/<int:pk>/reconcile/", views.sms_reconcile, name="sms_reconcile"),
]
