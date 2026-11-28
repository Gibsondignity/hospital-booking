# Public website and reception flow (Phase 2)

## Public routes

| Route | Access | Behavior |
| --- | --- | --- |
| `/` | Anonymous | Eye Solutions homepage using clinic contact details. |
| `/services/`, `/about/`, `/contact/` | Anonymous | Public information pages; no unverified services, providers, hours, or stock images are presented. |
| `/request-appointment/` | Anonymous | Collects contact name, phone, optional email, preferred service and date, with optional preferred time. It does not collect clinical history or register a patient. |
| `/request-received/` | Anonymous | Minimal acknowledgement; confirms receipt but not an appointment. No request or patient details are echoed. |
| `/dashboard/` | Authenticated staff | Existing dashboard, still available as `dashboard:home`; login preserves its deep-link `next` destination. |
| `/dashboard/settings/messaging-security/` | Clinic/system administrators | Configure the Ghana staff-notification destination and bounded server-side login/public-form limits. |

Legacy `/book-appointment/`, `/book-appointment.html`, and `/appointments/book-appointment/` paths redirect to the new request form and preserve query parameters. Public styles are local static assets. The public pages use no external font or script CDN; the only possible photograph is the clinic logo set in active configuration.

## Reception workflow

1. New requests appear in `/appointments/requests/`, which is restricted to reception and clinic administrators.
2. Reception reviews possible patient matches. If several patient records share the supplied phone, the inbox warns staff to verify identity rather than matching by phone alone.
3. Reception either links an existing patient or completes the protected patient registration form. A public visitor is never created as a patient by the public form.
4. Reception chooses an appointment type, practitioner if known, date, and time. A conflict leaves the request in the matched state so staff can select another slot.
5. Confirmation creates a normal `Appointment` with confirmed status, associated with the request through a database-enforced one-to-one relation. It appears in the existing appointment schedule and can be checked in through the usual route. `Visit.appointment` is also one-to-one, so a repeated check-in does not create another visit.
6. A submitted public request queues a pending acknowledgement for the visitor and, when configured, a concise staff notice. The acknowledgement says reception will confirm the requested time. Successful reception confirmation queues the confirmed date and time; successful cancellation queues a cancellation notice. These messages contain no clinical details.
7. New patient registration queues one Eye Solutions welcome containing the assigned patient number and both reception phone numbers. Matching a returning patient does not trigger a welcome. The outbox submits work after commit to the bounded background worker, and cron recovers queued work. Glasses renewal reminders remain opt-in and keep their existing schedule.

## Verification

- Public and dashboard verification covers anonymous appointment submission, both request outbox events, confirmed and cancelled appointment notices, administrator-only settings, Ghana phone normalization, and IP/username throttles. SMS provider calls are mocked during tests.
- `manage.py check` and `manage.py makemigrations --check` pass.
