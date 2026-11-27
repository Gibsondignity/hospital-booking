"""Shared response helpers for progressively enhanced dashboard forms."""

from django.http import HttpResponse
from django.shortcuts import render


def is_modal_request(request):
    return request.headers.get("HX-Request", "").lower() == "true"


def render_dashboard_form(request, template, context, *, status=200):
    """Render a normal page or its form fragment for the shared HTMX dialog."""
    context = {**context, "modal_request": is_modal_request(request)}
    context["base_template"] = (
        "dashboard/modal_shell.html" if context["modal_request"] else "dashboard/base.html"
    )
    response = render(request, template, context, status=status)
    response["Vary"] = ", ".join(filter(None, [response.get("Vary"), "HX-Request"]))
    return response


def form_saved_response(request, fallback):
    """Close a modal after a successful HTMX save, or use the direct URL flow."""
    if is_modal_request(request):
        response = HttpResponse(status=204)
        response["HX-Trigger"] = "clinic-modal-saved"
        return response
    from django.shortcuts import redirect

    return redirect(fallback)
