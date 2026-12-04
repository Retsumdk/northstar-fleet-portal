"""Samsara webhook: authenticate, validate, resolve the vehicle, append, or quarantine."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audit.chain import chain_hash, head_hash
from ..config import Settings
from ..models import QuarantineEvent, TelemetryReading, Vehicle
from ..schemas import SamsaraPayload
from .units import celsius_to_fahrenheit


class WebhookError(Exception):
    status_code = 400
    code = "invalid_payload"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class SignatureMissingSecret(WebhookError):
    """The server has no shared secret configured, so it cannot authenticate anyone."""

    status_code = 503
    code = "webhook_secret_not_configured"


class BadSignature(WebhookError):
    status_code = 401
    code = "bad_signature"


class StaleTimestamp(WebhookError):
    status_code = 401
    code = "stale_timestamp"


class PayloadTooLarge(WebhookError):
    status_code = 413
    code = "payload_too_large"


@dataclass(frozen=True)
class IngestResult:
    """What the route needs to hand an accepted reading to the rule that decides alerts."""

    event_id: str
    status: str
    vehicle_pk: int | None = None
    device_ts: datetime | None = None
    temp_c: float | None = None
    position: tuple[float, float] | None = None


def verify_signature(
    raw_body: bytes,
    signature: str | None,
    timestamp: str | None,
    settings: Settings,
    now: datetime | None = None,
) -> None:
    """HMAC-SHA256 over the raw body, constant-time compare, with a replay window.

    Fails closed: an unset secret refuses every call rather than accepting unsigned ones.
    """
    secret = settings.samsara_webhook_secret
    if not secret:
        raise SignatureMissingSecret(
            "SAMSARA_WEBHOOK_SECRET is not configured; refusing unsigned webhook traffic"
        )
    if not signature:
        raise BadSignature("missing X-Samsara-Signature")
    provided = signature.strip()
    if provided.startswith("sha256="):
        provided = provided[len("sha256=") :]
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided.lower(), expected):
        raise BadSignature("signature does not match the raw body")
    if timestamp:
        try:
            sent = datetime.fromtimestamp(float(timestamp), tz=UTC)
        except (TypeError, ValueError) as exc:
            raise BadSignature("X-Samsara-Timestamp is not a unix timestamp") from exc
        current = now or datetime.now(UTC)
        if abs((current - sent).total_seconds()) > settings.replay_window_seconds:
            raise StaleTimestamp("X-Samsara-Timestamp is outside the replay window")


def _resolve_vehicle(session: Session, identifier: str) -> Vehicle | None:
    """Vehicle ID first, then Samsara device ID, per DESIGN §0.8."""
    found = session.execute(
        select(Vehicle).where(Vehicle.vehicle_id == identifier)
    ).scalar_one_or_none()
    if found is not None:
        return found
    return session.execute(
        select(Vehicle).where(Vehicle.samsara_device_id == identifier)
    ).scalar_one_or_none()


def _quarantine(
    session: Session,
    raw_body: bytes,
    reason: str,
    vehicle_ref: str = "",
    event_id: str = "",
) -> IngestResult:
    body = raw_body.decode("utf-8", errors="replace")[:1000]
    fields: dict[str, object] = {
        "raw_body_hash": hashlib.sha256(raw_body).hexdigest(),
        "vehicle_ref": vehicle_ref[:80],
        "event_id": event_id[:120],
        "reason": reason[:200],
        "payload": body,
    }
    prev = head_hash(session, QuarantineEvent)
    session.add(QuarantineEvent(**fields, prev_hash=prev, row_hash=chain_hash(fields, prev)))
    session.commit()
    return IngestResult(event_id=event_id, status="quarantined")


def ingest(
    session: Session,
    raw_body: bytes,
    signature: str | None,
    timestamp: str | None,
    settings: Settings,
    now: datetime | None = None,
) -> IngestResult:
    if len(raw_body) > settings.max_webhook_bytes:
        raise PayloadTooLarge(
            f"payload is {len(raw_body)} bytes; the limit is {settings.max_webhook_bytes}"
        )
    verify_signature(raw_body, signature, timestamp, settings, now=now)

    try:
        document = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise WebhookError(f"body is not JSON: {exc.msg}") from exc
    if not isinstance(document, dict):
        raise WebhookError("body must be one JSON object, not a list or scalar")
    try:
        payload = SamsaraPayload.model_validate(document)
    except ValueError as exc:
        raise WebhookError(f"payload does not match the documented schema: {exc}") from exc

    current = now or datetime.now(UTC)
    device_ts = (
        payload.timestamp if payload.timestamp.tzinfo else payload.timestamp.replace(tzinfo=UTC)
    )
    if device_ts > current + timedelta(seconds=settings.future_skew_seconds):
        raise WebhookError("timestamp is more than five minutes in the future")

    existing = session.execute(
        select(TelemetryReading.id).where(TelemetryReading.event_id == payload.eventId)
    ).scalar_one_or_none()
    if existing is not None:
        return IngestResult(event_id=payload.eventId, status="duplicate")

    vehicle = _resolve_vehicle(session, payload.vehicleId)
    if vehicle is None:
        result = _quarantine(
            session,
            raw_body,
            f"unknown vehicle {payload.vehicleId!r}: not a Vehicle ID or Samsara Device ID",
            vehicle_ref=payload.vehicleId,
            event_id=payload.eventId,
        )
        return IngestResult(event_id=payload.eventId, status=result.status)

    payload_fields: dict[str, object] = {
        "event_id": payload.eventId,
        "vehicle_pk": vehicle.id,
        "device_ts": device_ts,
        "temp_c": payload.tempCelsius,
        "temp_f": celsius_to_fahrenheit(payload.tempCelsius),
        "setpoint_c": payload.setPointCelsius,
        "lat": payload.gpsCoords.lat if payload.gpsCoords else None,
        "lng": payload.gpsCoords.lng if payload.gpsCoords else None,
        "speed_mph": payload.gpsCoords.speedMph if payload.gpsCoords else None,
    }
    prev_hash = head_hash(session, TelemetryReading)
    row = TelemetryReading(
        **payload_fields,
        prev_hash=prev_hash,
        row_hash=chain_hash(payload_fields, prev_hash),
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        # A concurrent delivery of the same eventId won the race; the row still exists once.
        session.rollback()
        return IngestResult(event_id=payload.eventId, status="duplicate")
    return IngestResult(
        event_id=payload.eventId,
        status="accepted",
        vehicle_pk=vehicle.id,
        device_ts=device_ts,
        temp_c=payload.tempCelsius,
        position=(payload.gpsCoords.lat, payload.gpsCoords.lng),
    )
