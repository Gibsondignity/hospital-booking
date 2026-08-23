"""Clinical module URL declarations."""

from django.urls import path

from . import views

app_name = "clinical"

urlpatterns = [
    path("worklist/", views.practitioner_worklist, name="worklist"),
    path("consultation/start/<int:visit_pk>/", views.consultation_start, name="consultation_start"),
    path("consultation/observations/<int:visit_pk>/", views.preconsultation_start, name="preconsultation_start"),
    path("consultation/<int:visit_pk>/", views.consultation_workspace, name="consultation"),
    path("consultation/<int:visit_pk>/complete/", views.visit_complete, name="visit_complete"),
    path("examination/<int:pk>/", views.examination_detail, name="examination_detail"),
    path("examination/<int:pk>/amend/", views.examination_amend, name="examination_amend"),
    path("prescription/<int:pk>/print/", views.prescription_print, name="prescription_print"),
    path("diagnoses/search/", views.ajax_diagnoses, name="ajax_diagnoses"),
]
