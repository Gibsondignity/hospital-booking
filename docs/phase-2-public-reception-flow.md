# Public website and reception flow (Phase 2)

## Public routes

| Route | Access | Behavior |
| --- | --- | --- |
| `/` | Anonymous | Clinic homepage using the active `ClinicConfiguration` identity and contact details. |
| `/services/`, `/about/`, `/contact/` | Anonymous | Public information pages; no unverified services, providers, hours, or stock images are presented. |
| `/request-appointment/` | Anonymous | Collects contact name, phone, optional email, preferred service and date, with optional preferred time. It does not collect clinical history or register a patient. |
| `/request-received/` | Anonymous | Minimal acknowledgement; confirms receipt but not an appointment. No request or patient details are echoed. |
| `/dashboard/` | Authenticated staff | Existing dashboard, still available as `dashboard:home`; login preserves its deep-link `next` destination. |

Legacy `/book-appointment/`, `/book-appointment.html`, and `/appointments/book-appointment/` paths redirect to the new request form and preserve query parameters. Public styles are local static assets. The public pages use no external font or script CDN; the only possible photograph is the clinic logo set in active configuration.

## Reception workflow

1. New requests appear in `/appointments/requests/`, which is restricted to reception and clinic administrators.
2. Reception reviews possible patient matches. If several patient records share the supplied phone, the inbox warns staff to verify identity rather than matching by phone alone.
3. Reception either links an existing patient or completes the protected patient registration form. A public visitor is never created as a patient by the public form.
4. Reception chooses an appointment type, practitioner if known, date, and time. A conflict leaves the request in the matched state so staff can select another slot.
5. Confirmation creates a normal `Appointment` associated with the request through a database-enforced one-to-one relation. It appears in the existing appointment schedule and can be checked in through the usual route. `Visit.appointment` is also one-to-one, so a repeated check-in does not create another visit.
6. The public receipt page does not send an SMS. Reception registration uses the same atomic patient, audit and SMS outbox operation as the staff patient form. A welcome is queued once only when the patient agrees to SMS; matching a returning patient does not trigger it. A bounded background worker sends after commit, and cron recovers queued work.

## Verification

- The full Django suite passes: 189 tests.
- Public tests cover anonymous page browsing, a mobile-ready booking form and acknowledgement, active clinic identity, legacy booking redirects, reception-only inbox access, returning and new patient conversion, SMS eligibility, shared-phone review, conflict retry, repeated conversion submission, and exactly one visit after check-in.
- `manage.py check` and `manage.py makemigrations --check` pass.
