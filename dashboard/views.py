from datetime import datetime, time, timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.utils import timezone

from accounts.models import StaffRole
from appointment.models import Appointment
from clinical.models import ClinicalExamination, EyeglassPrescription, FollowUpRecommendation
from optical.models import CollectionRecordLine, OpticalOrder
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


@login_required
def dashboard(request):
    today = timezone.localdate()
    period = request.GET.get("period", "7d")
    period = period if period in PERIODS else "7d"
    range_start = _period_start(today, period)
    chart_start = today - timedelta(days=29)
    today_start, today_end = _day_bounds(today)

    role = request.user.role
    can_view_patients = request.user.has_perm("patients.view_patient")
    can_view_appointments = request.user.has_perm("appointment.view_appointment")
    can_view_visits = request.user.has_perm("visits.view_visit")
    can_view_clinical = role in CLINICAL_ROLES and request.user.has_perm("clinical.view_clinicalexamination")
    can_view_prescriptions = request.user.has_perm("clinical.view_eyeglassprescription") or request.user.has_perm("clinical.view_finalized_prescription")
    can_view_optical = request.user.has_perm("optical.view_opticalorder")
    is_practitioner = role in PRACTITIONER_ROLES

    appointments_scope = Appointment.objects.filter(appointment_date=today)
    visits_scope = Visit.objects.filter(checked_in_at__range=(today_start, today_end))
    if is_practitioner:
        appointments_scope = appointments_scope.filter(practitioner=request.user)
        visits_scope = visits_scope.filter(practitioner=request.user)

    appointment_counts = appointments_scope.aggregate(
        total=Count("id"),
        completed=Count("id", filter=Q(status=Appointment.Status.COMPLETED)),
        remaining=Count("id", filter=Q(status__in=[Appointment.Status.SCHEDULED, Appointment.Status.CONFIRMED, Appointment.Status.CHECKED_IN, Appointment.Status.IN_CONSULTATION])),
    )
    visit_counts = visits_scope.aggregate(
        waiting=Count("id", filter=Q(status=Visit.Status.WAITING)),
        in_consultation=Count("id", filter=Q(status=Visit.Status.IN_CONSULTATION)),
        completed=Count("id", filter=Q(status=Visit.Status.COMPLETED)),
    )

    has_optical_records = False
    glasses_ready = 0
    renewals_due_30d = 0
    if can_view_optical:
        has_optical_records = OpticalOrder.objects.exists() or CollectionRecordLine.objects.exists()
        if has_optical_records:
            glasses_ready = OpticalOrder.objects.filter(status=OpticalOrder.Status.READY).count()
            renewals_due_30d = CollectionRecordLine.objects.due_soon(days=30, on_date=today).count()

    metrics = {
        "active_patients": Patient.objects.filter(is_active=True).count() if can_view_patients else 0,
        "today_appointments": appointment_counts["total"],
        "appointments_completed": appointment_counts["completed"],
        "appointments_remaining": appointment_counts["remaining"],
        "waiting_patients": visit_counts["waiting"],
        "in_consultation": visit_counts["in_consultation"],
        "completed_today": visit_counts["completed"],
        "new_patients_today": Patient.objects.filter(registered_at__range=(today_start, today_end)).count() if can_view_patients else 0,
        "new_patients_this_month": Patient.objects.filter(registered_at__date__range=(today.replace(day=1), today)).count() if can_view_patients else 0,
        "glasses_ready": glasses_ready,
        "renewals_due_30d": renewals_due_30d,
        "follow_ups_due_soon": 0,
        "prescriptions_expiring": 0,
        "draft_examinations": 0,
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

    # 30-day completed visits by day + appointment outcomes over last 30 days
    days_30 = [chart_start + timedelta(days=i) for i in range(30)]
    chart_start_dt, chart_end_dt = _day_bounds(chart_start)[0], today_end

    visit_trend_scope = Visit.objects.filter(status=Visit.Status.COMPLETED)
    appointment_30_scope = Appointment.objects.filter(appointment_date__range=(chart_start, today))
    if is_practitioner:
        visit_trend_scope = visit_trend_scope.filter(practitioner=request.user)
        appointment_30_scope = appointment_30_scope.filter(practitioner=request.user)

    visit_rows_30 = (
        visit_trend_scope.filter(consultation_ended_at__range=(chart_start_dt, chart_end_dt))
        .annotate(day=TruncDate("consultation_ended_at"))
        .values("day")
        .annotate(total=Count("id"))
    ) if can_view_visits else []
    visit_map_30 = {row["day"]: row["total"] for row in visit_rows_30}
    visits_30d_chart = {
        "labels": [day.strftime("%d %b") for day in days_30],
        "values": [visit_map_30.get(day, 0) for day in days_30],
        "total": sum(visit_map_30.values()),
    }

    status_names = dict(Appointment.Status.choices)
    outcomes_30d_chart = [
        {"label": status_names[row["status"]], "value": row["total"], "status": row["status"]}
        for row in appointment_30_scope.values("status").annotate(total=Count("id")).order_by("-total")
        if row["total"]
    ] if can_view_appointments else []

    # Preserve trend_chart for selected period context consumers
    days = [range_start + timedelta(days=i) for i in range((today - range_start).days + 1)]
    appt_period_scope = Appointment.objects.filter(appointment_date__range=(range_start, today))
    if is_practitioner:
        appt_period_scope = appt_period_scope.filter(practitioner=request.user)
    appt_rows = appt_period_scope.values("appointment_date").annotate(total=Count("id"))
    appt_values = {row["appointment_date"]: row["total"] for row in appt_rows}
    trend_chart = {
        "labels": [day.strftime("%d %b") for day in days],
        "appointments": [appt_values.get(day, 0) for day in days],
        "visits": [visit_map_30.get(day, 0) for day in days],
    }

    return render(request, "dashboard/dashboard.html", {
        "today": today,
        "chart_start": chart_start,
        "period": period,
        "periods": PERIODS,
        "metrics": metrics,
        "trend_chart": trend_chart,
        "visits_30d_chart": visits_30d_chart,
        "outcomes_30d_chart": outcomes_30d_chart,
        "has_optical_records": has_optical_records,
        "can_view_patients": can_view_patients,
        "can_view_appointments": can_view_appointments,
        "can_view_visits": can_view_visits,
        "can_view_clinical": can_view_clinical,
        "can_view_prescriptions": can_view_prescriptions,
        "can_view_optical": can_view_optical,
        "is_practitioner": is_practitioner,
        "follow_ups": [],
    })
