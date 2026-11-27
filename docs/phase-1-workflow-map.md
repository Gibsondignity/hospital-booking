# Staff dashboard workflow map (Phase 1)

Branch: `eye-clinic-management`. This is a code and local-database map, not a production deployment audit.

This document records the Phase 1 route state. The public homepage and reception request flow are now documented in [`phase-2-public-reception-flow.md`](phase-2-public-reception-flow.md); the current staff dashboard route is `/dashboard/`.

## Routes and workflows

| Area / route | Status | Main staff roles | Reads and writes | Next step |
| --- | --- | --- | --- | --- |
| `/` | Working | All authenticated staff | Dashboard metrics from appointments, visits, patients, clinical records, optical orders, and audit events; no writes | Role-specific suggested action links to the schedule, queue, clinical list, optical orders, or directory |
| `/accounts/login/`, `/accounts/logout/`, `/accounts/profile/` | Working | All staff | Authentication/session and own profile | Sign in or use the dashboard |
| `/accounts/staff/`, `/accounts/staff/new/` | Working | System and clinic administrators | User, role/group, staff profile, identifier sequence, and audit event | Assign staff to the applicable clinic workflow |
| `/patients/`, `/patients/search/` | Working | Staff with patient view permission | Active patient search and paginated directory; lookup returns at most 8 results per page | Open the patient profile |
| `/patients/new/`, `/patients/<id>/edit/` | Working | Receptionists and clinical staff as permitted | Patient identity, normalized phone, duplicate checks, photo upload, identifiers, and audit event | Reuse that record for visits and appointments |
| `/patients/<id>/` | Working, with one fallback placeholder for unknown tabs | Staff with patient view permission; sensitive history and clinical tabs are additionally permission checked | Patient contact details, visits, appointments, clinical and optical history | Schedule, check in, or continue care |
| `/patients/<id>/medical-history/` | Working | Clinical staff with history-change permission | Medical history and audit event; GET is read-only | Return to the patient overview |
| `/appointments/`, `/appointments/new/` | Working | Reception and clinicians as permitted | Schedule, practitioner, patient, status, and audit event | Check in a scheduled patient |
| `/appointments/<id>/check-in/`, `/appointments/<id>/status/` | Working with guarded transitions | Reception for check-in; appointment change permission for status | One visit per appointment; appointment and visit updates are transactional | Add the visit to the waiting queue |
| `/visits/`, `/visits/queue/`, `/visits/walk-in/` | Working | Reception; clinicians can work assigned visits | Visit, visit number, patient/practitioner links, and audit event | Begin the consultation |
| `/visits/<id>/status/` and `/clinical/consultation/<visit-id>/` | Working | Clinicians; status permissions are checked server side | Consultation and clinical records; visit and linked appointment state advance together in a transaction | Complete and finalize the encounter |
| `/clinical/examinations/`, `/clinical/prescriptions/`, `/clinical/follow-ups/`, `/clinical/prescription/<id>/print/` | Working | Clinical staff with relevant permissions | Existing clinical records and printable prescription | Review history or continue care |
| `/optical/` and `/optical/orders/...`, `/optical/frames/`, `/optical/lenses/`, `/optical/labs/` | Working | Optical staff and administrators by permission | Optical orders, production, quality checks, collection, frame inventory movements, catalog records | Record the next optical order stage |
| `/admin/` | Working Django administration; configuration is managed here | Django staff with model permissions | Clinic configuration and administrative records | Return to staff dashboard |
| Anonymous `/` and the old public booking routes | Public site not implemented on this branch | Patients | No public booking writes | Build a clinic-branded public appointment request flow in a later phase and route accepted requests to reception |

All staff routes use authentication and Django permission decorators. Navigation visibility is a convenience; it is not the authorization boundary. Long consultation records remain readable on their workspace, with each editable clinical section loaded into the shared accessible dialog and a direct URL fallback. Search and filter forms use the same dialog pattern. The `/admin/` settings screen remains Django administration, outside the dashboard modal layout.

## Phase 1 verification

- Django 5.2.19, the latest 5.2 patch selected for the Python 3.13 host.
- `manage.py check` and `makemigrations --check --dry-run` pass.
- Patient, appointment, visit, staff, clinical, and optical regression suite: 180 tests pass on Django 5.2.19.
- With 1,000 synthetic patients, appointment form HTML is 18,413 bytes and runs zero patient-table queries while no patient is selected, down 74.2% from the 71,327-byte audited baseline with one full patient-table query.
- Isolated Chrome against synthetic data exercised duplicate warning, invalid registration corrected in place, keyboard patient selection, walk-in save, appointment check-in, clinician consultation start, and modal focus return. At a 390 px viewport, the page stayed at `scrollX=0` on a horizontal touch outside the table; the 349 px table wrapper contains its 860 px table.
- The deployed migration state and a pre-deletion database copy are not available in this workspace, so the production migration rehearsal remains unverified.

## Legacy booking migration findings

The current local SQLite database has applied `appointment.0002_remove_doctor_hospital_delete_appointment_and_more` and `dashboard.0004_remove_blockedtimeslot_created_by_and_more`. Its old `appointment_appointment` and `dashboard_booking` tables no longer exist, and this workspace does not contain a production database copy. No legacy rows were available to transfer or reconcile here.

The deleted public appointment schema held `full_name`, `email`, `phone`, `date`, `time`, `reason`, and old doctor/hospital IDs. The older dashboard schema also held `dashboard.Appointment` rows with those fields plus status and doctor/hospital/service IDs, and `dashboard.Booking` rows with appointment, user, booking date, and status. The current appointment requires a linked patient and uses an authenticated clinician account as practitioner. The old rows do not contain the patient date of birth, gender, patient number, or a reliable mapping from the old doctor directory to a clinic staff account. They therefore cannot be safely converted into live clinic appointments without identity and practitioner reconciliation.

Before rollout against a database that may still contain legacy bookings, take a restorable copy before applying these delete operations. Export and reconcile counts for each source table, preserve source primary keys and original field values, map contact details to an existing patient only after staff confirmation, map old doctors only after matching them to active clinic practitioners, and map date/time/status/service values with explicit review of conflicts and invalid dates. Then reconcile source rows to imported, intentionally excluded, and unresolved rows; compare by source ID and status; and sample-check patient/practitioner links on the copy. Do not run the destructive migration against production until that copy rehearsal passes. This environment did not have the deployed host or a pre-deletion database copy, so host migration state and that rehearsal remain unverified.
