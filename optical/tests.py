from datetime import date, datetime, time as dt_time, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from zoneinfo import ZoneInfo

from accounts.models import StaffRole
from clinic.models import AuditLog, ClinicConfiguration, SMSOutboxMessage
from clinic.services import SMSResult
from clinic.test_helpers import ClinicTestCase
from clinical.models import ClinicalExamination, Diagnosis, ExaminationDiagnosis, EyeglassPrescription
from clinical.services import finalize_examination, finalize_prescription, start_consultation
from clinic.sms import enqueue_due_renewals, process_outbox_message
from visits.models import Visit

from .models import (
    CollectionRecord,
    CollectionRecordLine,
    Frame,
    FrameCategory,
    InventoryMovement,
    LensFeature,
    LensProduct,
    OpticalLab,
    OpticalOrder,
    OpticalOrderItem,
    OpticalOrderStatusHistory,
    QualityCheck,
)
from .services import (
    add_order_item,
    adjust_frame_stock,
    cancel_order,
    collect_order,
    confirm_order,
    correct_collection_date,
    create_order_from_prescription,
    record_quality_check,
    recalculate_order,
    transition_order,
)


class OpticalTestCase(ClinicTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        call_command("setup_clinic_roles", stdout=StringIO())
        cls.optician = get_user_model().objects.create_user(username="optician", password="TestPass-482!", role=StaffRole.OPTICIAN, first_name="Esi", last_name="Optician")
        cls.optician.groups.add(Group.objects.get(name=StaffRole.OPTICIAN))
        cls.category = FrameCategory.objects.create(name="Full Rim")
        cls.frame = Frame.objects.create(sku="FR-001", brand="Vision", model_name="Classic", name="Classic", category=cls.category, selling_price=Decimal("450.00"), cost_price=Decimal("200.00"), quantity_in_stock=5, reorder_level=2)
        cls.feature = LensFeature.objects.create(code="AR", name="Anti-reflective", additional_price=Decimal("150.00"))
        cls.lens = LensProduct.objects.create(code="SV160", name="1.60 Single Vision", lens_type=LensProduct.LensType.SINGLE_VISION, material="Resin", refractive_index="1.60", selling_price=Decimal("700.00"), cost_price=Decimal("300.00"))
        cls.lens.available_features.add(cls.feature)
        cls.lab = OpticalLab.objects.create(name="Accra Optical Lab", phone="0240000000")

    def make_prescription(self, patient=None, *, valid_until=None):
        patient = patient or self.make_patient()
        issue_date = (
            valid_until - timedelta(days=365)
            if valid_until and valid_until < timezone.localdate()
            else timezone.localdate()
        )
        visit = Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        exam.chief_complaint = "Blurred vision"
        exam.save(update_fields=["chief_complaint", "updated_at"])
        diagnosis, _ = Diagnosis.objects.get_or_create(name="Comprehensive eye examination")
        ExaminationDiagnosis.objects.create(examination=exam, diagnosis=diagnosis, is_primary=True, created_by=self.clinician)
        prescription = EyeglassPrescription.objects.create(
            patient=patient, visit=visit, examination=exam, prescriber=self.clinician,
            od_sphere=Decimal("-2.50"), od_cylinder=Decimal("-0.75"), od_axis=90, od_add=Decimal("1.50"),
            os_sphere=Decimal("-1.75"), os_cylinder=Decimal("-0.50"), os_axis=85, os_add=Decimal("1.50"),
            binocular_pd=Decimal("63.00"), prescription_type=EyeglassPrescription.PrescriptionType.PROGRESSIVE,
            status=EyeglassPrescription.Status.DRAFT,
            issue_date=issue_date,
            valid_until=valid_until or timezone.localdate() + timedelta(days=365),
        )
        finalize_examination(exam, self.clinician)
        today = timezone.localdate()
        if valid_until and valid_until < today:
            with patch("django.utils.timezone.localdate", return_value=issue_date):
                finalize_prescription(prescription, self.clinician)
        else:
            finalize_prescription(prescription, self.clinician)
        exam.refresh_from_db()
        prescription.refresh_from_db()
        return prescription

    def make_order(self, prescription=None, *, frame=None, feature=True, **order_values):
        prescription = prescription or self.make_prescription()
        values = {
            "assigned_optician": self.optician,
            "expected_ready_date": timezone.localdate() + timedelta(days=7),
        }
        values.update(order_values)
        order = create_order_from_prescription(prescription, self.optician, **values)
        item = add_order_item(
            order, self.optician, pair_label="Distance pair", frame=frame or self.frame,
            patient_supplied_frame=False, patient_frame_description="", lens_product=self.lens,
            feature_ids=[self.feature.pk] if feature else [], quantity=1, other_service_price=Decimal("0.00"),
        )
        return order, item


class OpticalOrderTests(OpticalTestCase):
    def test_create_from_finalized_prescription_and_human_number(self):
        prescription = self.make_prescription()
        order = create_order_from_prescription(prescription, self.optician)
        self.assertEqual(order.patient, prescription.patient)
        self.assertEqual(order.prescription, prescription)
        self.assertEqual(order.visit, prescription.visit)
        self.assertRegex(order.order_number, r"^OPT-\d{6}$")

    def test_non_finalized_prescription_is_rejected(self):
        patient = self.make_patient()
        visit = Visit.objects.create(patient=patient, practitioner=self.clinician, created_by=self.receptionist)
        exam = start_consultation(visit, self.clinician)
        prescription = EyeglassPrescription.objects.create(
            patient=patient, visit=visit, examination=exam, prescriber=self.clinician,
            od_sphere=Decimal("-1.00"),
        )
        with self.assertRaises(ValidationError):
            create_order_from_prescription(prescription, self.optician)

    def test_invalid_patient_relationship_is_rejected(self):
        prescription = self.make_prescription()
        other = self.make_patient(first_name="Kofi", phone="0240000012")
        order = OpticalOrder(patient=other, prescription=prescription, visit=prescription.visit, prescribing_practitioner=prescription.prescriber, created_by=self.optician)
        with self.assertRaises(ValidationError):
            order.full_clean()

    def test_additional_orders_and_multiple_pairs_are_supported(self):
        prescription = self.make_prescription()
        first, _ = self.make_order(prescription)
        second, _ = self.make_order(prescription)
        add_order_item(second, self.optician, pair_label="Reading pair", frame=self.frame, patient_supplied_frame=False, patient_frame_description="", lens_product=self.lens, feature_ids=[], quantity=1, other_service_price=Decimal("0"))
        self.assertNotEqual(first.order_number, second.order_number)
        self.assertEqual(second.items.count(), 2)

    def test_patient_supplied_frame_skips_inventory(self):
        prescription = self.make_prescription()
        order = create_order_from_prescription(prescription, self.optician)
        item = add_order_item(order, self.optician, pair_label="Own frame", frame=None, patient_supplied_frame=True, patient_frame_description="Brown acetate frame", lens_product=self.lens, feature_ids=[], quantity=1, other_service_price=Decimal("0"))
        original = self.frame.quantity_in_stock
        confirm_order(order, self.optician)
        self.frame.refresh_from_db()
        self.assertFalse(item.frame_allocated)
        self.assertEqual(self.frame.quantity_in_stock, original)


class PrescriptionSnapshotAndPricingTests(OpticalTestCase):
    def test_snapshot_is_created_and_survives_prescription_change(self):
        prescription = self.make_prescription()
        order, item = self.make_order(prescription)
        confirm_order(order, self.optician)
        prescription.od_sphere = Decimal("-9.00")
        with self.assertRaises(ValidationError):
            prescription.save()
        item.refresh_from_db()
        self.assertEqual(item.od_sphere, Decimal("-2.50"))
        self.assertEqual(item.os_axis, 85)

    def test_frame_lens_extras_pricing_uses_decimal(self):
        order, item = self.make_order()
        order.refresh_from_db(); item.refresh_from_db()
        self.assertEqual(item.line_total, Decimal("1300.00"))
        self.assertEqual(order.total, Decimal("1300.00"))

    def test_percentage_discount(self):
        order, _ = self.make_order(discount_type=OpticalOrder.DiscountType.PERCENTAGE, discount_value=Decimal("10.00"))
        order = recalculate_order(order, self.optician)
        self.assertEqual(order.discount_amount, Decimal("130.00"))
        self.assertEqual(order.total, Decimal("1170.00"))

    def test_fixed_discount(self):
        order, _ = self.make_order(discount_type=OpticalOrder.DiscountType.FIXED, discount_value=Decimal("100.00"))
        order = recalculate_order(order, self.optician)
        self.assertEqual(order.total, Decimal("1200.00"))

    def test_invalid_discount_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(discount_type=OpticalOrder.DiscountType.PERCENTAGE, discount_value=Decimal("101.00"))
        with self.assertRaises(ValidationError):
            self.make_order(discount_type=OpticalOrder.DiscountType.FIXED, discount_value=Decimal("2000.00"))


class FrameInventoryTests(OpticalTestCase):
    def test_confirmation_allocates_stock_and_records_movement(self):
        order, item = self.make_order()
        before = self.frame.quantity_in_stock
        confirm_order(order, self.optician)
        self.frame.refresh_from_db(); item.refresh_from_db()
        self.assertEqual(self.frame.quantity_in_stock, before - 1)
        self.assertTrue(item.frame_allocated)
        self.assertTrue(InventoryMovement.objects.filter(order=order, movement_type=InventoryMovement.MovementType.ALLOCATION, quantity=-1).exists())

    def test_out_of_stock_and_sequential_final_stock_allocation_are_blocked(self):
        final_frame = Frame.objects.create(sku="LAST-1", name="Final frame", category=self.category, selling_price=Decimal("50"), quantity_in_stock=1)
        first, _ = self.make_order(frame=final_frame)
        second, _ = self.make_order(frame=final_frame)
        confirm_order(first, self.optician)
        with self.assertRaises(ValidationError):
            confirm_order(second, self.optician)
        final_frame.refresh_from_db()
        self.assertEqual(final_frame.quantity_in_stock, 0)

    def test_cancellation_before_production_restores_stock(self):
        order, _ = self.make_order()
        before = self.frame.quantity_in_stock
        confirm_order(order, self.optician)
        cancel_order(order, self.optician, "Patient changed their mind")
        self.frame.refresh_from_db()
        self.assertEqual(self.frame.quantity_in_stock, before)
        self.assertTrue(InventoryMovement.objects.filter(order=order, movement_type=InventoryMovement.MovementType.CANCELLATION).exists())

    def test_adjustment_creates_movement_and_prevents_negative_stock(self):
        before = self.frame.quantity_in_stock
        movement = adjust_frame_stock(self.frame, 3, InventoryMovement.MovementType.STOCK_IN, self.administrator, "Delivery")
        self.frame.refresh_from_db()
        self.assertEqual(self.frame.quantity_in_stock, before + 3)
        self.assertEqual(movement.quantity, 3)
        with self.assertRaises(ValidationError):
            adjust_frame_stock(self.frame, -100, InventoryMovement.MovementType.ADJUSTMENT, self.administrator, "Invalid")

    def test_low_and_out_of_stock_queries(self):
        Frame.objects.create(sku="LOW", name="Low", category=self.category, quantity_in_stock=1, reorder_level=2)
        Frame.objects.create(sku="OUT", name="Out", category=self.category, quantity_in_stock=0, reorder_level=2)
        self.assertTrue(Frame.objects.low_stock().filter(sku="LOW").exists())
        self.assertTrue(Frame.objects.out_of_stock().filter(sku="OUT").exists())


class WorkflowTests(OpticalTestCase):
    def confirmed_order(self, **values):
        order, _ = self.make_order(**values)
        return confirm_order(order, self.optician)

    def test_valid_status_workflow_and_history(self):
        order = self.confirmed_order()
        transition_order(order, OpticalOrder.Status.IN_PRODUCTION, self.optician)
        order.refresh_from_db()
        record_quality_check(order, self.optician, passed=True, notes="Verified")
        order.refresh_from_db()
        transition_order(order, OpticalOrder.Status.READY, self.optician)
        order.refresh_from_db()
        collect_order(order, self.optician, collector_type=CollectionRecord.CollectorType.PATIENT, collector_name="", collector_phone="", notes="")
        order.refresh_from_db()
        self.assertEqual(order.status, OpticalOrder.Status.COLLECTED)
        self.assertEqual(list(order.status_history.values_list("new_status", flat=True)), ["draft", "confirmed", "in_production", "quality_check", "ready", "collected"])

    def test_invalid_transition_is_rejected(self):
        order = self.confirmed_order()
        with self.assertRaises(ValidationError):
            transition_order(order, OpticalOrder.Status.COLLECTED, self.optician)

    def test_external_lab_tracking(self):
        order = self.confirmed_order(production_mode="external_lab", lab=self.lab, lab_job_reference="LAB-44")
        transition_order(order, OpticalOrder.Status.SENT_TO_LAB, self.optician)
        order.refresh_from_db()
        self.assertIsNotNone(order.sent_to_lab_at)
        transition_order(order, OpticalOrder.Status.RETURNED_FROM_LAB, self.optician)
        order.refresh_from_db()
        self.assertIsNotNone(order.returned_from_lab_at)

    def test_failed_qc_cannot_be_ready_or_collected(self):
        order = self.confirmed_order()
        transition_order(order, OpticalOrder.Status.IN_PRODUCTION, self.optician)
        order.refresh_from_db()
        record_quality_check(order, self.optician, passed=False, notes="Axis mismatch")
        order.refresh_from_db()
        self.assertEqual(order.status, OpticalOrder.Status.IN_PRODUCTION)
        with self.assertRaises(ValidationError):
            transition_order(order, OpticalOrder.Status.READY, self.optician)
        with self.assertRaises(ValidationError):
            collect_order(order, self.optician, collector_type="patient")

    def test_duplicate_collection_is_prevented(self):
        order = self.confirmed_order()
        transition_order(order, OpticalOrder.Status.IN_PRODUCTION, self.optician); order.refresh_from_db()
        record_quality_check(order, self.optician, passed=True); order.refresh_from_db()
        transition_order(order, OpticalOrder.Status.READY, self.optician); order.refresh_from_db()
        collect_order(order, self.optician, collector_type="patient")
        with self.assertRaises(ValidationError):
            collect_order(order, self.optician, collector_type="patient")

    def test_overdue_and_ready_notification_queries(self):
        order = self.confirmed_order(expected_ready_date=timezone.localdate() - timedelta(days=1))
        self.assertTrue(OpticalOrder.objects.overdue().filter(pk=order.pk).exists())
        transition_order(order, OpticalOrder.Status.IN_PRODUCTION, self.optician); order.refresh_from_db()
        record_quality_check(order, self.optician, passed=True); order.refresh_from_db()
        transition_order(order, OpticalOrder.Status.READY, self.optician)
        self.assertTrue(OpticalOrder.objects.ready_unnotified().filter(pk=order.pk).exists())


class CollectionRenewalTests(OpticalTestCase):
    def move_to_ready(self, order):
        confirm_order(order, self.optician)
        transition_order(order, OpticalOrder.Status.IN_PRODUCTION, self.optician)
        order.refresh_from_db()
        record_quality_check(order, self.optician, passed=True)
        order.refresh_from_db()
        transition_order(order, OpticalOrder.Status.READY, self.optician)
        order.refresh_from_db()

    def ready_order(self, *, quantity=1, patient=None):
        order, item = self.make_order(prescription=self.make_prescription(patient))
        if quantity != item.quantity:
            item.quantity = quantity
            item.save()
        self.move_to_ready(order)
        return order, item

    def test_handover_date_creates_the_two_year_cycle_and_branded_print(self):
        order, item = self.ready_order()
        handover = datetime(2026, 12, 10, 10, 0, tzinfo=ZoneInfo("Africa/Accra"))
        record = collect_order(
            order, self.optician, collected_at=handover,
            collector_type=CollectionRecord.CollectorType.PATIENT,
            collector_name="", collector_phone="", notes="",
            item_quantities={item.pk: {"quantity": 1, "fitting_notes": "Adjusted nose pads"}},
        )
        line = record.lines.get()
        self.assertEqual(line.renewal_due_date, date(2028, 12, 10))
        self.assertEqual(record.prescription_issue_id, order.prescription_issue_id)
        self.assertEqual(record.handed_over_by, self.optician)
        self.assertEqual(line.fitting_notes, "Adjusted nose pads")
        self.client.force_login(self.optician)
        printed = self.client.get(reverse("optical:collection_print", args=[record.pk]))
        self.assertEqual(printed.status_code, 200)
        self.assertContains(printed, "10 Dec 2028")
        self.assertContains(printed, "Patient number")

    def test_leap_day_clamps_to_february_28(self):
        from .models import glasses_renewal_due_date

        handover = datetime(2024, 2, 29, 11, 30, tzinfo=ZoneInfo("Africa/Accra"))
        self.assertEqual(glasses_renewal_due_date(handover, self.configuration), date(2026, 2, 28))

    def test_ready_uncollected_order_has_no_collection_cycle(self):
        order, _item = self.ready_order()
        self.assertFalse(CollectionRecordLine.objects.filter(order_item__order=order).exists())
        self.assertIsNone(order.collection_at)

    def test_two_pairs_share_a_handover_and_partial_handover_keeps_separate_events(self):
        order, first = self.make_order()
        first.quantity = 2
        first.save()
        second = add_order_item(
            order, self.optician, pair_label="Reading pair", frame=self.frame,
            patient_supplied_frame=False, patient_frame_description="", lens_product=self.lens,
            quantity=1, feature_ids=[], other_service_price=Decimal("0.00"),
        )
        self.move_to_ready(order)
        handover1 = datetime(2026, 12, 10, 10, 0, tzinfo=ZoneInfo("Africa/Accra"))
        first_record = collect_order(
            order, self.optician, collected_at=handover1, collector_type="patient",
            item_quantities={first.pk: {"quantity": 1}, second.pk: {"quantity": 1}},
        )
        self.assertEqual(first_record.lines.count(), 2)
        order.refresh_from_db()
        self.assertEqual(order.status, OpticalOrder.Status.READY)
        handover2 = datetime(2026, 12, 17, 15, 0, tzinfo=ZoneInfo("Africa/Accra"))
        second_record = collect_order(
            order, self.optician, collected_at=handover2, collector_type="patient",
            item_quantities={first.pk: {"quantity": 1}},
        )
        order.refresh_from_db()
        self.assertEqual(order.status, OpticalOrder.Status.COLLECTED)
        self.assertEqual(order.collection_records.count(), 2)
        self.assertEqual(second_record.lines.get().renewal_due_date, date(2028, 12, 17))

    def test_early_renewal_links_old_cycle_and_starts_due_date_on_new_handover(self):
        patient = self.make_patient()
        old_order, old_item = self.ready_order(patient=patient)
        old_record = collect_order(
            old_order, self.optician, collected_at=datetime(2026, 12, 10, 10, tzinfo=ZoneInfo("Africa/Accra")),
            collector_type="patient",
        )
        old_cycle = old_record.lines.get()
        prescription = self.make_prescription(patient)
        order = create_order_from_prescription(prescription, self.optician, renewal_of=old_cycle)
        item = add_order_item(
            order, self.optician, renewal_of=old_cycle, pair_label="Renewed pair", frame=self.frame,
            patient_supplied_frame=False, patient_frame_description="", lens_product=self.lens,
            quantity=1, feature_ids=[], other_service_price=Decimal("0.00"),
        )
        self.move_to_ready(order)
        new_record = collect_order(
            order, self.optician, collected_at=datetime(2027, 1, 3, 10, tzinfo=ZoneInfo("Africa/Accra")),
            collector_type="patient",
        )
        new_cycle = new_record.lines.get()
        old_cycle.refresh_from_db()
        self.assertEqual(new_cycle.previous_cycle_id, old_cycle.pk)
        self.assertEqual(new_cycle.renewal_due_date, date(2029, 1, 3))
        self.assertFalse(old_cycle.is_active_cycle)
        self.assertEqual(old_cycle.remaining_quantity, 0)

    def test_corrected_collection_date_recalculates_pending_reminder(self):
        order, item = self.ready_order()
        record = collect_order(
            order, self.optician,
            collected_at=datetime(2026, 12, 10, 10, tzinfo=ZoneInfo("Africa/Accra")),
            collector_type="patient",
        )
        due = date(2028, 12, 10)
        reminder = SMSOutboxMessage.objects.create(
            patient=order.patient, event=SMSOutboxMessage.Event.GLASSES_RENEWAL,
            renewal_due_date=due, event_key=f"glasses-renewal:{order.patient_id}:{due.isoformat()}",
            status=SMSOutboxMessage.Status.QUEUED, message="Pending renewal",
        )
        corrected_at = datetime(2026, 11, 30, 9, tzinfo=ZoneInfo("Africa/Accra"))
        correction = correct_collection_date(
            record, self.optician, corrected_collected_at=corrected_at,
            reason="Verified against the signed collection book.",
        )
        line = record.lines.get()
        reminder.refresh_from_db()
        self.assertEqual(correction.old_collected_at, record.collected_at)
        self.assertEqual(line.renewal_due_date, date(2028, 11, 30))
        self.assertEqual(reminder.renewal_due_date, date(2028, 11, 30))
        self.assertEqual(reminder.event_key, f"glasses-renewal:{order.patient_id}:2028-11-30")
        self.assertEqual(record.effective_collected_at, corrected_at)

    def test_cron_groups_same_patient_date_and_dispatches_only_once(self):
        clinic = ClinicConfiguration.active()
        clinic.glasses_renewal_sms_enabled = True
        clinic.glasses_renewal_reminder_time = dt_time(9, 0)
        clinic.glasses_renewal_catch_up_days = 0
        clinic.save(update_fields=["glasses_renewal_sms_enabled", "glasses_renewal_reminder_time", "glasses_renewal_catch_up_days", "updated_at"])
        patient = self.make_patient(sms_opt_in=True)
        today = timezone.localdate()
        previous_handover = datetime(
            today.year - 2, today.month, today.day, 10, 0, tzinfo=ZoneInfo("Africa/Accra"),
        )
        for _ in range(2):
            order, _item = self.ready_order(patient=patient)
            collect_order(order, self.optician, collected_at=previous_handover, collector_type="patient")
        self.assertEqual(CollectionRecordLine.objects.active_cycles().filter(collection_record__patient=patient, renewal_due_date=today).count(), 2)
        run_at = datetime.combine(today, dt_time(10, 0), tzinfo=ZoneInfo("Africa/Accra"))
        with patch("clinic.management.commands.process_clinic_sms.timezone.now", return_value=run_at), \
             patch("clinic.sms.send_sms", return_value=SMSResult("accepted", "arkesel", "accepted", "renewal-1")) as send:
            call_command("process_clinic_sms", batch_size=10)
            call_command("process_clinic_sms", batch_size=10)
        reminders = SMSOutboxMessage.objects.filter(
            patient=patient, event=SMSOutboxMessage.Event.GLASSES_RENEWAL,
        )
        self.assertEqual(reminders.count(), 1)
        self.assertEqual(reminders.get().status, SMSOutboxMessage.Status.ACCEPTED)
        self.assertEqual(reminders.get().provider_reference, "renewal-1")
        send.assert_called_once()

    def test_cron_rechecks_preference_before_dispatch(self):
        clinic = ClinicConfiguration.active()
        clinic.glasses_renewal_sms_enabled = True
        clinic.glasses_renewal_reminder_time = dt_time(9, 0)
        clinic.save(update_fields=["glasses_renewal_sms_enabled", "glasses_renewal_reminder_time", "updated_at"])
        patient = self.make_patient(sms_opt_in=True)
        today = timezone.localdate()
        order, _item = self.ready_order(patient=patient)
        collect_order(
            order, self.optician,
            collected_at=datetime(today.year - 2, today.month, today.day, 10, tzinfo=ZoneInfo("Africa/Accra")),
            collector_type="patient",
        )
        now = datetime.combine(today, dt_time(10, 0), tzinfo=ZoneInfo("Africa/Accra"))
        with patch("clinic.management.commands.process_clinic_sms.timezone.now", return_value=now):
            self.assertEqual(enqueue_due_renewals(now=now, limit=10), 1)
        patient.sms_opt_in = False
        patient.save(update_fields=["sms_opt_in", "updated_at"])
        row = SMSOutboxMessage.objects.get(patient=patient, event=SMSOutboxMessage.Event.GLASSES_RENEWAL)
        with patch("clinic.sms.timezone.now", return_value=now), patch("clinic.sms.send_sms") as send:
            process_outbox_message(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, SMSOutboxMessage.Status.SUPPRESSED)
        self.assertIn("not agreed", row.suppressed_reason)
        send.assert_not_called()

    def test_dry_run_previews_missed_renewals_without_enabling_or_writing(self):
        clinic = ClinicConfiguration.active()
        clinic.glasses_renewal_sms_enabled = False
        clinic.glasses_renewal_reminder_time = dt_time(9, 0)
        clinic.glasses_renewal_catch_up_days = 7
        clinic.save(update_fields=["glasses_renewal_sms_enabled", "glasses_renewal_reminder_time", "glasses_renewal_catch_up_days", "updated_at"])
        patient = self.make_patient(sms_opt_in=True)
        due_date = timezone.localdate() - timedelta(days=3)
        collected_day = due_date.replace(year=due_date.year - 2)
        order, _item = self.ready_order(patient=patient)
        collect_order(
            order, self.optician,
            collected_at=datetime.combine(collected_day, dt_time(10, 0), tzinfo=ZoneInfo("Africa/Accra")),
            collector_type="patient",
        )
        now = datetime.combine(timezone.localdate(), dt_time(10, 0), tzinfo=ZoneInfo("Africa/Accra"))
        output = StringIO()
        with patch("clinic.management.commands.process_clinic_sms.timezone.now", return_value=now):
            call_command("process_clinic_sms", batch_size=10, dry_run=True, stdout=output)
        self.assertIn("1 patient/date renewal group", output.getvalue())
        self.assertIn("sending is disabled", output.getvalue())
        self.assertFalse(SMSOutboxMessage.objects.filter(event=SMSOutboxMessage.Event.GLASSES_RENEWAL).exists())


class PrescriptionValidityPermissionAndViewTests(OpticalTestCase):
    def test_expired_prescription_blocked_without_override_and_logged_with_override(self):
        prescription = self.make_prescription(valid_until=timezone.localdate() - timedelta(days=1))
        order, _ = self.make_order(prescription)
        with self.assertRaises(ValidationError):
            confirm_order(order, self.optician)
        confirm_order(order, self.administrator, expired_override_reason="Clinical review approved")
        order.refresh_from_db()
        self.assertEqual(order.expired_prescription_override_by, self.administrator)
        self.assertTrue(AuditLog.objects.filter(action="optical.expired_prescription_override", resource_id=str(order.pk)).exists())

    def test_role_permissions(self):
        self.assertTrue(self.optician.has_perm("optical.confirm_optical_order"))
        self.assertFalse(self.receptionist.has_perm("optical.manage_optical_production"))
        self.assertTrue(self.receptionist.has_perm("optical.view_opticalorder"))
        self.assertTrue(self.clinician.has_perm("optical.view_opticalorder"))
        self.assertFalse(self.clinician.has_perm("optical.adjust_frame_stock"))
        self.assertTrue(self.administrator.has_perm("optical.adjust_frame_stock"))
        self.assertTrue(self.accountant.has_perm("optical.view_opticalorder"))
        self.assertFalse(self.accountant.has_perm("optical.change_opticalorder"))

    def test_optician_can_render_create_order_and_receptionist_cannot(self):
        prescription = self.make_prescription()
        self.client.force_login(self.optician)
        self.assertEqual(self.client.get(reverse("optical:order_create", args=[prescription.pk])).status_code, 200)
        self.client.force_login(self.receptionist)
        self.assertEqual(self.client.get(reverse("optical:order_create", args=[prescription.pk])).status_code, 403)

    def test_patient_profile_shows_optical_history(self):
        order, _ = self.make_order()
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse("patients:detail", args=[order.patient_id]), {"tab": "optical"})
        self.assertContains(response, "Optical / Glasses")
        self.assertContains(response, order.order_number)

    def test_order_detail_and_list_use_professional_tables(self):
        order, _ = self.make_order()
        self.client.force_login(self.optician)
        self.assertContains(self.client.get(reverse("optical:order_detail", args=[order.pk])), "Financial summary")
        self.assertContains(self.client.get(reverse("optical:order_list")), 'class="data-table"', html=False)

    def test_important_actions_are_audited_without_clinical_notes(self):
        order, _ = self.make_order()
        confirm_order(order, self.optician)
        event = AuditLog.objects.filter(action="optical.order_confirmed", resource_id=str(order.pk)).get()
        self.assertEqual(event.metadata["order_number"], order.order_number)
        self.assertNotIn("clinical_notes", event.metadata)
