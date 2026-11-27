from datetime import datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.db.models.functions import TruncDate, TruncMonth
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffRole
from appointment.models import Appointment
from clinic.models import AuditLog
from clinical.models import ClinicalExamination, EyeglassPrescription, FollowUpRecommendation
from patients.models import Patient
from visits.models import Visit

PERIODS = {"today": ("Today", 1), "7d": ("Last 7 days", 7), "month": ("This month", None)}
CLINICAL_ROLES = {StaffRole.SYSTEM_ADMIN, StaffRole.CLINIC_ADMIN, StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST, StaffRole.NURSE}
PRACTITIONER_ROLES = {StaffRole.OPTOMETRIST, StaffRole.OPHTHALMOLOGIST}


def _day_bounds(day):
    zone = timezone.get_current_timezone()
    return timezone.make_aware(datetime.combine(day, time.min), zone), timezone.make_aware(datetime.combine(day, time.max), zone)


def _period_start(today, period):
    return today.replace(day=1) if period == "month" else today - timedelta(days=PERIODS[period][1] - 1)


def _duration_label(delta):
    hours, minutes = divmod(max(0, int(delta.total_seconds() // 60)), 60)
    return f"{hours} hr {minutes} min" if hours and minutes else f"{hours} hr" if hours else f"{minutes} min"


@login_required
def dashboard(request):
    today, now = timezone.localdate(), timezone.localtime()
    period = request.GET.get("period", "7d")
    period = period if period in PERIODS else "7d"
    range_start = _period_start(today, period)
    today_start, today_end = _day_bounds(today)
    role = request.user.role
    can_view_patients = request.user.has_perm("patients.view_patient")
    can_view_appointments = request.user.has_perm("appointment.view_appointment")
    can_view_visits = request.user.has_perm("visits.view_visit")
    can_view_clinical = role in CLINICAL_ROLES and request.user.has_perm("clinical.view_clinicalexamination")
    can_view_prescriptions = request.user.has_perm("clinical.view_eyeglassprescription") or request.user.has_perm("clinical.view_finalized_prescription")
    is_practitioner = role in PRACTITIONER_ROLES

    appointments_scope = Appointment.objects.filter(appointment_date=today)
    visits_scope = Visit.objects.filter(checked_in_at__range=(today_start, today_end))
    if is_practitioner:
        appointments_scope = appointments_scope.filter(practitioner=request.user)
        visits_scope = visits_scope.filter(practitioner=request.user)
    appointment_counts = appointments_scope.aggregate(
        total=Count("id"), completed=Count("id", filter=Q(status=Appointment.Status.COMPLETED)),
        remaining=Count("id", filter=Q(status__in=[Appointment.Status.SCHEDULED, Appointment.Status.CONFIRMED, Appointment.Status.CHECKED_IN, Appointment.Status.IN_CONSULTATION])),
    )
    visit_counts = visits_scope.aggregate(
        waiting=Count("id", filter=Q(status=Visit.Status.WAITING)),
        in_consultation=Count("id", filter=Q(status=Visit.Status.IN_CONSULTATION)),
        completed=Count("id", filter=Q(status=Visit.Status.COMPLETED)),
    )
    metrics = {
        "active_patients": Patient.objects.filter(is_active=True).count() if can_view_patients else 0,
        "today_appointments": appointment_counts["total"], "appointments_completed": appointment_counts["completed"],
        "appointments_remaining": appointment_counts["remaining"], "waiting_patients": visit_counts["waiting"],
        "in_consultation": visit_counts["in_consultation"], "completed_today": visit_counts["completed"],
        "new_patients_today": Patient.objects.filter(registered_at__range=(today_start, today_end)).count() if can_view_patients else 0,
        "new_patients_this_month": Patient.objects.filter(registered_at__date__range=(today.replace(day=1), today)).count() if can_view_patients else 0,
        "follow_ups_due_soon": 0, "prescriptions_expiring": 0, "draft_examinations": 0,
    }
    clinical_scope = ClinicalExamination.objects.all()
    follow_up_scope = FollowUpRecommendation.objects.filter(required=True, completed_at__isnull=True)
    if is_practitioner:
        clinical_scope = clinical_scope.filter(practitioner=request.user)
        follow_up_scope = follow_up_scope.filter(examination__practitioner=request.user)
    if can_view_clinical:
        metrics["draft_examinations"] = clinical_scope.filter(status__in=[ClinicalExamination.Status.DRAFT, ClinicalExamination.Status.IN_PROGRESS]).count()
        metrics["follow_ups_due_soon"] = follow_up_scope.filter(due_date__lte=today + timedelta(days=7)).count()
    prescription_scope = EyeglassPrescription.objects.filter(status=EyeglassPrescription.Status.ACTIVE)
    if is_practitioner:
        prescription_scope = prescription_scope.filter(prescriber=request.user)
    if can_view_prescriptions:
        metrics["prescriptions_expiring"] = prescription_scope.filter(valid_until__range=(today, today + timedelta(days=30))).count()

    today_appointments = appointments_scope.select_related("patient", "practitioner").order_by("appointment_time")[:8] if can_view_appointments else []
    waiting_queue = list(visits_scope.select_related("patient", "practitioner", "appointment").filter(status__in=[Visit.Status.WAITING, Visit.Status.IN_CONSULTATION]).order_by("checked_in_at")[:8]) if can_view_visits else []
    for visit in waiting_queue:
        anchor = visit.consultation_started_at if visit.status == Visit.Status.IN_CONSULTATION else visit.checked_in_at
        visit.duration_label = _duration_label(now - timezone.localtime(anchor))
        visit.wait_is_long = visit.status == Visit.Status.WAITING and now - timezone.localtime(visit.checked_in_at) >= timedelta(minutes=30)

    if is_practitioner:
        active_visit = next((visit for visit in waiting_queue if visit.status == Visit.Status.IN_CONSULTATION), None)
        if active_visit:
            next_action = {"label": "Continue your consultation", "url": reverse("clinical:consultation", kwargs={"visit_pk": active_visit.pk})}
        elif any(visit.status == Visit.Status.WAITING for visit in waiting_queue):
            next_action = {"label": "Open the next patient in the queue", "url": reverse("visits:queue")}
        else:
            next_action = {"label": "Review today's clinical list", "url": reverse("clinical:consultation_list")}
    elif role == StaffRole.RECEPTIONIST:
        next_action = {"label": "Check in today's scheduled patients", "url": f"{reverse('appointment:list')}?date={today.isoformat()}"} if appointment_counts["remaining"] else {"label": "Review the waiting queue", "url": reverse("visits:queue")}
    elif role == StaffRole.OPTICIAN and request.user.has_perm("optical.view_opticalorder"):
        next_action = {"label": "Review optical orders", "url": reverse("optical:dashboard")}
    elif can_view_appointments:
        next_action = {"label": "Review today's appointments", "url": f"{reverse('appointment:list')}?date={today.isoformat()}"}
    elif can_view_patients:
        next_action = {"label": "Open the patient directory", "url": reverse("patients:list")}
    else:
        next_action = {"label": "Review your staff profile", "url": reverse("accounts:profile")}

    days = [range_start + timedelta(days=i) for i in range((today - range_start).days + 1)]
    appointment_trend_scope, visit_trend_scope = Appointment.objects.all(), Visit.objects.filter(status=Visit.Status.COMPLETED)
    if is_practitioner:
        appointment_trend_scope = appointment_trend_scope.filter(practitioner=request.user)
        visit_trend_scope = visit_trend_scope.filter(practitioner=request.user)
    appointment_rows = appointment_trend_scope.filter(appointment_date__range=(range_start, today)).values("appointment_date").annotate(total=Count("id"))
    appointment_values = {row["appointment_date"]: row["total"] for row in appointment_rows}
    visit_rows = visit_trend_scope.filter(consultation_ended_at__date__range=(range_start, today)).annotate(day=TruncDate("consultation_ended_at")).values("day").annotate(total=Count("id"))
    visit_values = {row["day"]: row["total"] for row in visit_rows}
    trend_chart = {"labels": [day.strftime("%d %b") for day in days], "appointments": [appointment_values.get(day, 0) for day in days], "visits": [visit_values.get(day, 0) for day in days]}
    status_names = dict(Appointment.Status.choices)
    status_chart = [{"label": status_names[row["status"]], "value": row["total"], "status": row["status"]} for row in appointments_scope.values("status").annotate(total=Count("id")) if row["total"]]

    month_anchor = today.replace(day=1)
    months = []
    for offset in range(5, -1, -1):
        year, month = month_anchor.year, month_anchor.month - offset
        while month <= 0:
            month, year = month + 12, year - 1
        months.append(month_anchor.replace(year=year, month=month))
    patient_rows = Patient.objects.filter(registered_at__date__gte=months[0]).annotate(month=TruncMonth("registered_at")).values("month").annotate(total=Count("id")) if can_view_patients else []
    patient_values = {timezone.localtime(row["month"]).date().replace(day=1): row["total"] for row in patient_rows}
    patient_chart = {"labels": [month.strftime("%b %Y") for month in months], "values": [patient_values.get(month, 0) for month in months]}

    follow_ups = list(follow_up_scope.select_related("patient", "examination__practitioner").filter(due_date__lte=today + timedelta(days=30)).order_by("due_date")[:6]) if can_view_clinical else []
    for item in follow_ups:
        difference = (item.due_date - today).days
        item.due_label = "Today" if difference == 0 else "Tomorrow" if difference == 1 else f"{abs(difference)} days overdue" if difference < 0 else f"In {difference} days"
        item.is_overdue = difference < 0
    renewals = list(prescription_scope.select_related("patient").filter(valid_until__range=(today - timedelta(days=30), today + timedelta(days=30))).order_by("valid_until")[:6]) if can_view_prescriptions else []
    for item in renewals:
        difference = (item.valid_until - today).days
        item.expiry_label = f"{abs(difference)} days overdue" if difference < 0 else "Expires today" if difference == 0 else f"{difference} days left"
        item.is_overdue = difference < 0

    workload = []
    if request.user.is_clinic_administrator:
        workload = get_user_model().objects.filter(is_active=True, role__in=PRACTITIONER_ROLES).annotate(
            scheduled_count=Count("practitioner_appointments", filter=Q(practitioner_appointments__appointment_date=today), distinct=True),
            waiting_count=Count("practitioner_visits", filter=Q(practitioner_visits__checked_in_at__range=(today_start, today_end), practitioner_visits__status=Visit.Status.WAITING), distinct=True),
            consulting_count=Count("practitioner_visits", filter=Q(practitioner_visits__checked_in_at__range=(today_start, today_end), practitioner_visits__status=Visit.Status.IN_CONSULTATION), distinct=True),
            completed_count=Count("practitioner_visits", filter=Q(practitioner_visits__consultation_ended_at__range=(today_start, today_end), practitioner_visits__status=Visit.Status.COMPLETED), distinct=True),
        ).order_by("first_name", "last_name")[:8]
    recent_activity = AuditLog.objects.select_related("actor").only("action", "timestamp", "actor__first_name", "actor__last_name", "actor__username").order_by("-timestamp")[:8] if request.user.has_perm("clinic.view_clinic_audit") else []

    return render(request, "dashboard/dashboard.html", {
        "today": today, "period": period, "periods": PERIODS, "metrics": metrics,
        "today_appointments": today_appointments, "waiting_queue": waiting_queue, "trend_chart": trend_chart,
        "status_chart": status_chart, "patient_chart": patient_chart, "follow_ups": follow_ups,
        "renewals": renewals, "workload": workload, "recent_activity": recent_activity,
        "can_view_patients": can_view_patients, "can_view_appointments": can_view_appointments,
        "can_view_visits": can_view_visits, "can_view_clinical": can_view_clinical,
        "can_view_prescriptions": can_view_prescriptions, "is_practitioner": is_practitioner,
        "is_receptionist": role == StaffRole.RECEPTIONIST, "is_accountant": role == StaffRole.ACCOUNTANT,
        "next_action": next_action,
    })
