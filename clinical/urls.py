"""Clinical module URL declarations."""

from django.urls import path

from . import views

app_name = "clinical"

urlpatterns = [
    path("consultations/", views.consultation_list, name="consultation_list"),
    path("examinations/", views.examination_list, name="examination_list"),
    path("prescriptions/", views.prescription_list, name="prescription_list"),
    path("follow-ups/", views.follow_up_list, name="follow_up_list"),
    path("worklist/", views.practitioner_worklist, name="worklist"),
    path("consultation/start/<int:visit_pk>/", views.consultation_start, name="consultation_start"),
    path("consultation/observations/<int:visit_pk>/", views.preconsultation_start, name="preconsultation_start"),
    path("consultation/<int:visit_pk>/", views.consultation_workspace, name="consultation"),
    path("consultation/<int:visit_pk>/complete/", views.visit_complete, name="visit_complete"),
    path("examination/<int:pk>/", views.examination_detail, name="examination_detail"),
    path("examination/<int:pk>/amend/", views.examination_amend, name="examination_amend"),
    path("examination/<int:pk>/patient-summary/release/", views.patient_summary_release, name="patient_summary_release"),
    path("examination/<int:pk>/patient-summary/", views.patient_summary, name="patient_summary"),
    path("prescription/<int:pk>/", views.prescription_detail, name="prescription_detail"),
    path("prescription/<int:pk>/finalize/", views.prescription_finalize, name="prescription_finalize"),
    path("prescription/<int:pk>/print/", views.prescription_print, name="prescription_print"),
    path("diagnoses/search/", views.ajax_diagnoses, name="ajax_diagnoses"),
]
