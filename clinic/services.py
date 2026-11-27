"""Small reusable services shared across clinic modules."""

import logging
import re
from dataclasses import dataclass

import requests
from django.conf import settings
from django.db import transaction

from .models import AuditLog, IdentifierSequence

logger = logging.getLogger(__name__)
SENSITIVE_KEY_PARTS = {
    "password", "secret", "api_key", "token", "clinical_notes", "complaint",
    "medical_history", "presenting_history", "assessment", "impression", "diagnosis", "notes",
}


def next_identifier(*, key, prefix):
    with transaction.atomic():
        sequence, _ = IdentifierSequence.objects.select_for_update().get_or_create(key=key)
        value = sequence.next_value
        sequence.next_value = value + 1
        sequence.save(update_fields=["next_value"])
        return f"{prefix}-{value:06d}"


def log_event(*, actor, action, resource, metadata=None):
    safe_metadata = {
        key: value
        for key, value in (metadata or {}).items()
        if not any(part in key.lower() for part in SENSITIVE_KEY_PARTS)
    }
    return AuditLog.objects.create(actor=actor if getattr(actor, "is_authenticated", False) else None, action=action, resource_type=resource._meta.label_lower, resource_id=str(resource.pk), metadata=safe_metadata)


@dataclass(frozen=True)
class SMSResult:
    outcome: str
    provider: str
    detail: str = ""
    provider_reference: str = ""


PHONE_E164_GHANA = re.compile(r"^\+233\d{9}$")


def normalise_ghana_phone(phone):
    digits = "".join(character for character in str(phone or "") if character.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("0"):
        digits = "233" + digits[1:]
    if digits.startswith("233"):
        return "+" + digits
    return "+" + digits if digits else ""


def valid_ghana_phone(phone):
    return bool(PHONE_E164_GHANA.fullmatch(normalise_ghana_phone(phone)))


def send_sms(*, recipient, message, sender=None):
    """Send one SMS through Arkesel v2 and classify safe vs uncertain outcomes."""
    provider = getattr(settings, "SMS_PROVIDER", "arkesel")
    api_key = getattr(settings, "ARKESEL_API_KEY", "") or getattr(settings, "ARKESSEL_API_KEY", "")
    if not api_key:
        return SMSResult("retryable", provider, "SMS provider is not configured.")
    if provider != "arkesel":
        return SMSResult("rejected", provider, "Unsupported SMS provider.")
    normalized_recipient = normalise_ghana_phone(recipient)
    if not PHONE_E164_GHANA.fullmatch(normalized_recipient):
        return SMSResult("rejected", provider, "Recipient is not a valid Ghana phone number.")
    sender = sender or getattr(settings, "ARKESEL_SENDER_ID", "") or getattr(settings, "ARKESSEL_SENDER_ID", "")
    if not sender:
        return SMSResult("retryable", provider, "SMS sender ID is not configured.")

    headers = {"api-key": api_key, "Content-Type": "application/json"}
    payload = {"sender": sender, "message": message, "recipients": [normalized_recipient]}
    callback_url = getattr(settings, "ARKESEL_DELIVERY_CALLBACK_URL", "")
    webhook_secret = getattr(settings, "ARKESEL_WEBHOOK_SECRET", "")
    if callback_url and webhook_secret:
        payload["callback_url"] = callback_url
    try:
        response = requests.post(
            "https://sms.arkesel.com/api/v2/sms/send",
            headers=headers,
            json=payload,
            timeout=(3.05, 10),
        )
    except requests.ConnectTimeout:
        return SMSResult("retryable", provider, "Connection timed out before the provider request was sent.")
    except requests.Timeout:
        logger.warning("SMS provider response timed out; delivery outcome is uncertain.")
        return SMSResult("uncertain", provider, "Provider response timed out; reconcile before retrying.")
    except requests.RequestException:
        logger.warning("SMS provider connection failed; delivery outcome is uncertain.")
        return SMSResult("uncertain", provider, "Provider connection failed; reconcile before retrying.")

    if response.status_code == 429:
        return SMSResult("retryable", provider, "Provider rate limited the request.")
    if response.status_code >= 500:
        return SMSResult("uncertain", provider, f"Provider returned HTTP {response.status_code}; reconcile before retrying.")
    if response.status_code >= 400:
        return SMSResult("rejected", provider, f"Provider rejected the request (HTTP {response.status_code}).")
    if response.status_code != 200:
        return SMSResult("uncertain", provider, f"Unexpected provider HTTP {response.status_code}; reconcile before retrying.")

    try:
        body = response.json()
    except (ValueError, requests.JSONDecodeError):
        logger.warning("SMS provider returned an unreadable response after HTTP 200.")
        return SMSResult("uncertain", provider, "Provider response was unreadable; reconcile before retrying.")
    if not isinstance(body, dict) or str(body.get("status", "")).lower() != "success":
        return SMSResult("rejected", provider, "Provider rejected the SMS request.")

    data = body.get("data")
    reference = ""
    if isinstance(data, dict):
        reference = str(data.get("id") or "")
        if not reference:
            return SMSResult("uncertain", provider, "Provider accepted the HTTP request without a message reference; reconcile before retrying.")
    elif isinstance(data, list):
        if len(data) != 1 or not isinstance(data[0], dict):
            return SMSResult("uncertain", provider, "Provider response did not identify this recipient; reconcile before retrying.")
        reference = str(data[0].get("id") or "")
        if not reference:
            return SMSResult("rejected", provider, "Provider did not accept the recipient in its HTTP 200 response.")
    else:
        return SMSResult("uncertain", provider, "Provider response omitted recipient details; reconcile before retrying.")
    return SMSResult("accepted", provider, "Provider accepted the SMS request.", reference)
