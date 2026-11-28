from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path("forgot-password/code/", views.recovery_code, name="recovery_code"),
    path("forgot-password/new-password/", views.recovery_set_password, name="recovery_set_password"),
    path("forgot-password/complete/", views.recovery_complete, name="recovery_complete"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("profile/", views.profile, name="profile"),
    path("profile/recovery-phone/", views.profile_phone_enroll, name="profile_phone_enroll"),
    path("profile/recovery-phone/verify/", views.profile_phone_verify, name="profile_phone_verify"),
    path("staff/", views.staff_list, name="staff_list"),
    path("staff/new/", views.staff_create, name="staff_create"),
    path("staff/<int:pk>/", views.staff_detail, name="staff_detail"),
    path("staff/<int:pk>/edit/", views.staff_edit, name="staff_edit"),
]
