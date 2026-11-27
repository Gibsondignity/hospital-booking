from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("public_site.urls")),
    path("dashboard/", include("dashboard.urls")),
    path("accounts/", include("accounts.urls")),
    path("communications/", include("clinic.urls")),
    path("patients/", include("patients.urls")),
    path("appointments/book-appointment/", RedirectView.as_view(url="/request-appointment/", query_string=True, permanent=True)),
    path("appointments/", include("appointment.urls")),
    path("visits/", include("visits.urls")),
    path("clinical/", include("clinical.urls")),
    path("optical/", include("optical.urls")),
]

if settings.DEBUG:
    urlpatterns += [path("__reload__/", include("django_browser_reload.urls"))]
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
