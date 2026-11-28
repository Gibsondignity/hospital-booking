from django.http import HttpResponsePermanentRedirect
from django.shortcuts import redirect, render
from django.db import transaction
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from appointment.forms import AppointmentRequestForm
from clinic.services import allow_public_submission
from clinic.sms import enqueue_appointment_request_messages


@require_GET
def home(request):
    return render(request, "public_site/home.html")


@require_GET
def services(request):
    return render(request, "public_site/section.html", {"active_section": "services"})


@require_GET
def about(request):
    return render(request, "public_site/section.html", {"active_section": "about"})


@require_GET
def contact(request):
    return render(request, "public_site/section.html", {"active_section": "contact"})


@require_http_methods(["GET", "POST"])
def request_appointment(request):
    form = AppointmentRequestForm(request.POST or None)
    if request.method == "POST":
        if not allow_public_submission(request, request.POST.get("phone", "")):
            form.add_error(None, "Too many submissions. Please wait before sending another request.")
            return render(request, "public_site/request_appointment.html", {"form": form}, status=429)
        if form.is_valid():
            with transaction.atomic():
                appointment_request = form.save()
                enqueue_appointment_request_messages(appointment_request)
            return redirect("public_site:request_received")
    return render(request, "public_site/request_appointment.html", {"form": form})


@require_GET
def request_received(request):
    return render(request, "public_site/request_received.html")


@require_GET
def legacy_booking(request):
    destination = reverse("public_site:request_appointment")
    query_string = request.META.get("QUERY_STRING", "")
    return HttpResponsePermanentRedirect(f"{destination}?{query_string}" if query_string else destination)


@require_GET
def legacy_hospitals(request):
    return redirect("public_site:services", permanent=True)
