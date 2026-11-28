# Eye Clinic Management System

The `eye-clinic-management` branch converts the original multi-hospital appointment prototype into a dedicated, single-clinic eye-care management system. The `main` branch remains unchanged.

## Implemented foundation

- Single active clinic configuration with contact details, branding, Ghana cedi currency, Africa/Accra timezone, configurable business-number prefixes, appointment duration and prescription validity defaults.
- One Django user account per staff member, staff profiles, nine role groups and enforced server-side permissions.
- Patient registration, independent patient numbers, Ghana phone normalisation, duplicate warnings, Ghana Card uniqueness, search, pagination and longitudinal patient profiles.
- Separate basic medical histories with clinician-only access.
- Eye-clinic appointments with references, practitioner validation, clash prevention and tracked status.
- Appointment check-in, walk-in encounters, waiting queue and consultation status transitions.
- Public eye-clinic website at `/` with clinic-configured contact details and a responsive appointment request form; staff dashboard remains at `/dashboard/`.
- Reception-only public request inbox. Reception matches or registers a patient, checks availability, and confirms a request into one appointment. Check-in creates the visit on the same operational timeline.
- Dashboard metrics calculated only from real patient, appointment and visit records.
- Privacy-conscious audit events and a transactional SMS outbox. A new patient gets one Eye Solutions welcome with their assigned patient number. Public requests queue a separate pending acknowledgement and reception notice; reception confirmation and cancellation queue patient messages after successful status changes. SMS provider calls run after commit in the background.
- Signed Arkesel delivery callbacks distinguish provider acceptance from delivery. Timeouts and expired worker claims remain uncertain until reception checks provider history; safe transport failures retry with capped backoff.

## Application structure

- `accounts`: staff authentication, central user roles and staff account management.
- `clinic`: clinic configuration, staff profiles, business-number sequences, audit events, roles, SMS outbox workers and communication history.
- `patients`: patient identity, medical history, search and patient profiles.
- `appointment`: eye-clinic scheduling and appointment check-in.
- `visits`: actual clinic encounters, walk-ins and waiting queues.
- `dashboard`: responsive clinic dashboard and shared authenticated navigation.
- `public_site`: public clinic pages and visitor appointment-request intake.

## Staff roles

| Role | Current access |
| --- | --- |
| System Administrator | All configured application permissions |
| Clinic Administrator | All configured application permissions |
| Optometrist | Patients, appointments, visits, medical histories and consultation state |
| Ophthalmologist | Patients, appointments, visits, medical histories and consultation state |
| Nurse | Patients, appointments, visits and read-only sensitive medical history |
| Receptionist | Patient registration, appointment requests, appointments, check-in and walk-ins |
| Optician | Read-only patient, appointment and visit access |
| Pharmacist / Dispensing Staff | Read-only patient and visit access |
| Accountant / Cashier | Read-only patient, appointment and visit access; finance permissions arrive with billing |

Permissions are assigned through Django groups. Hidden navigation is supplementary; each internal route enforces authentication and permissions on the backend.

The public site uses the active clinic configuration for its name, logo, phone, email and address. It does not publish practitioner profiles, clinic hours, service claims, or stock photography without verified clinic information. Legacy `/book-appointment/`, `/book-appointment.html`, and `/appointments/book-appointment/` links lead to the request form.

## Business identifiers

Patient numbers use the configured patient prefix and an independent sequence, for example `EC-000001`. Appointment numbers use `APT-000001`, visits use `VIS-000001`, and staff profiles use `STF-000001`. These identifiers do not derive from database primary keys.

## Appointment and visit workflow

1. Register or locate a patient.
2. Schedule an eye examination, consultation, refraction, review, follow-up, emergency or another appointment type.
3. Check in a scheduled or confirmed appointment to create exactly one actual visit.
4. Alternatively, create a walk-in visit without an appointment.
5. A clinician starts the consultation and subsequently marks the visit complete.
6. Appointment state follows the corresponding visit state.

## Environment variables

Copy `.env.example` to `.env` and configure the selected values before starting Django. Values exported by the shell or deployment environment take precedence. At minimum configure:

- `DJANGO_SECRET_KEY`: required whenever `DJANGO_DEBUG=False`.
- `DJANGO_DEBUG`: `True` only for local development.
- `DJANGO_ALLOWED_HOSTS`: comma-separated host names.
- `DJANGO_TRUSTED_PROXY_IPS`: optional comma-separated IPs of reverse proxies you operate. Forwarded client IP headers are ignored unless the direct peer is in this list.
- `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_SECURE_HSTS_SECONDS`, `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS`, `DJANGO_SECURE_HSTS_PRELOAD`: deployment HTTPS and HSTS controls; production defaults enable HTTPS redirects and one year of HSTS. Enable subdomain coverage and preloading only after confirming that every applicable hostname supports HTTPS.
- `DB_ENGINE`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`: database settings; SQLite is supported locally and PostgreSQL can be configured for production.
- `ARKESEL_API_KEY`, `ARKESEL_SENDER_ID`, `SMS_PROVIDER`: SMS provider settings; exported host values take precedence over `.env`, and within the same source the corrected `ARKESEL_*` names take precedence over legacy `ARKESSEL_*` aliases when both are non-empty.
- `ARKESEL_WEBHOOK_SECRET`, `ARKESEL_DELIVERY_CALLBACK_URL`: optional signed delivery callback settings. Set both after creating an Arkesel webhook secret and deploying the public HTTPS callback at `/communications/arkesel/delivery-report/`.

Clinic administrators can set the appointment-request SMS destination and configure login/public-form throttles under Dashboard → Settings → Messaging & Security. The destination is optional until configured and must be a Ghana number. Login defaults to 5 failures per IP and normalized username within 15 minutes, followed by a 15-minute cooldown. Public forms allow 5 submissions per IP and valid phone number per 15 minutes, followed by a 30-minute cooldown. Safe minimum and maximum values are enforced server-side. Provider credentials remain in environment configuration and are never shown in the dashboard.

Staff can recover passwords only by SMS to a verified phone on their account. Codes expire after five minutes, are single-use, allow five entry attempts, and have a 60-second resend cooldown. Existing staff phone values are not considered verified. Each staff member can add or update a recovery phone from My profile after re-entering their password and confirming the SMS code. For the initial superuser with no verified phone, run `python manage.py setup_superuser_recovery_phone <username>` from a trusted server console; the command prompts for the number without echoing it and queues a verification code through the normal outbox. The superuser must sign in and enter that code before SMS recovery is available. No email recovery path is provided.

Password recovery, appointment submissions, and recovery-phone enrollment use the configured public-form throttle limits by client IP and available normalized account/phone identifiers. If a deployment uses a reverse proxy, configure only its trusted IPs in `DJANGO_TRUSTED_PROXY_IPS`; otherwise the application uses the direct remote address and ignores `X-Forwarded-For`.

The project settings load the project-root `.env` by absolute path for both Django web processes and management commands. Host-exported variables take precedence over the file. The file is ignored by Git and must not be committed. Production deployments can instead configure variables through Docker Compose, systemd, or the deployment platform.

Run the one-shot SMS recovery worker every five minutes. It uses the same Django settings and database as web workers; `--dry-run` only reads the eligible queue and reports counts without patient names or phone numbers. On this development host the checkout is `/Users/besitzer/Desktop/Work/hospital-booking` and its interpreter is `/Users/besitzer/Desktop/Work/hospital-booking/venv/bin/python`; production project, virtualenv, and log paths are not available from this workspace. Replace the three `/ABS/...` paths with the actual paths on the deployment host.

```cron
*/5 * * * * /ABS/venv/bin/python /ABS/project/manage.py process_clinic_sms --batch-size 100 >> /ABS/logs/clinic-sms.log 2>&1
```

Glasses renewal reminders are disabled by default. After confirming the clinic's reminder time and current patient consent/contact data, enable them on the active clinic configuration. The default policy sends once on the due date from 09:00 Africa/Accra. `glasses_renewal_catch_up_days` defaults to `0`; use `process_clinic_sms --dry-run` to review aggregate candidate volumes before configuring an explicit catch-up window. A missing historical handover date remains in the staff review worklist and is excluded from reminders until corrected with an audit reason.

Reception can view masked communication history at `/communications/sms/`. An uncertain result must be checked in Arkesel history before a staff member marks it safe to retry.

Staff administrators can open Details and Edit actions in Staff & users. System/clinic administrators manage ordinary staff accounts; only Django superusers can manage administrator or superuser accounts. Ordinary role editing never sets Django's superuser flag. Role and active-status edits require an in-browser confirmation and are recorded with the actor and changed fields in the audit log.

For an existing deployment, run `python manage.py setup_clinic_roles` after migrating so the receptionist group receives the new history and reconciliation permissions. Delivery changes from `accepted` to `delivered` only when the signed callback is configured and verified; without both callback settings, accepted messages remain accepted in history.

## Local setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py setup_clinic_roles
python manage.py createsuperuser
python manage.py runserver
```

After creating a superuser, use `/admin/` to create the clinic configuration. Administrators can then create staff accounts through the application or configure staff profiles through Django administration.

## Verification

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate --check
python manage.py test --verbosity 2
```

The public-to-reception workflow and verification are summarized in [`docs/phase-2-public-reception-flow.md`](docs/phase-2-public-reception-flow.md). Phase 1 staff routes, permissions, and the legacy booking migration map remain in [`docs/phase-1-workflow-map.md`](docs/phase-1-workflow-map.md).

Development-only database files, uploads, secrets, Python bytecode and virtual environments are ignored by Git.

## Security and migration notes

The branch removes obsolete public self-registration, CSRF-exempt public booking, multi-hospital management, generic doctors, duplicate bookings, blocked slots and old hospital-specific audit models. Existing historical migrations are retained so clean databases can still replay the original migration history before applying the eye-clinic transformation.

Production startup fails when `DJANGO_SECRET_KEY` is absent and debugging is disabled. Medical history is not available to receptionists or cashiers, and audit metadata excludes passwords, tokens, API keys and clinical notes.

## Remaining planned work

Prescription reminders, pharmacy inventory, accounting and scheduled SMS reminders remain separate later phases. The configured SMS provider must be available before registration messages can be delivered.
