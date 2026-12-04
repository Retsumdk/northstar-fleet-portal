"""Alert lifecycle, in one place: engine verdict -> append-only event -> SMS -> acknowledge.

Nothing here edits a row. `alert_events` only grows; an alert's current status is a fold over
its own events, which is what makes "who acknowledged what, and when" provable (REQ-05).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit.chain import chain_hash, head_hash
from ..config import Settings
from ..engine import ThresholdConfig
from ..engine import thresholds as engine
from ..models import AlertEvent, Vehicle, VehicleStateRow
from .sms import SmsGateway, alert_body, normalise_numbers

MIN_NOTE = 3
MAX_NOTE = 1000


class AlertError(Exception):
    status_code = 400
    code = "alert_error"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class AlertNotFound(AlertError):
    status_code = 404
    code = "alert_not_found"


class AlertConflict(AlertError):
    status_code = 409
    code = "alert_conflict"


class StillExcursing(AlertError):
    status_code = 409
    code = "still_excursing"


def check_note(note: str) -> str:
    """A note is the corrective action on the FSMA record; a blank one is not a record."""
    clean = " ".join(str(note or "").split())
    if len(clean) < MIN_NOTE:
        raise AlertError(f"note must be at least {MIN_NOTE} characters")
    if len(clean) > MAX_NOTE:
        raise AlertError(f"note must be at most {MAX_NOTE} characters")
    return clean


def alert_key_for(vehicle: Vehicle, started_at: datetime) -> str:
    """One alert per excursion: the vehicle and the instant the clock started."""
    stamp = engine.aware(started_at).strftime("%Y%m%dT%H%M%S")
    return f"ALR-{vehicle.vehicle_id}-{stamp}"


def config_for(settings: Settings) -> ThresholdConfig:
    """Build the rule's knobs from the process settings, in one place."""
    return ThresholdConfig(
        alert_f=settings.alert_threshold_f,
        watch_f=settings.watch_f,
        alert_after_minutes=settings.excursion_alert_minutes,
        stale_gap_seconds=settings.stale_gap_seconds,
        no_signal_after_minutes=settings.stale_alert_minutes,
    )


def load_snapshot(session: Session, vehicle_pk: int) -> engine.VehicleSnapshot:
    row = session.get(VehicleStateRow, vehicle_pk)
    if row is None:
        return engine.VehicleSnapshot()
    try:
        recent = [float(value) for value in json.loads(row.recent or "[]")]
    except (TypeError, ValueError):
        recent = []
    return engine.VehicleSnapshot(
        state=row.state or engine.OK,
        last_at=row.last_at,
        last_temp_f=row.last_temp_f,
        recent=recent,
        excursion_seconds=float(row.excursion_seconds or 0.0),
        peak_f=row.peak_f,
        excursion_started_at=row.excursion_started_at,
        alert_opened_at=row.alert_opened_at,
        no_signal_at=row.no_signal_at,
    )


def save_snapshot(
    session: Session,
    vehicle_pk: int,
    snap: engine.VehicleSnapshot,
    position: tuple[float, float] | None = None,
) -> None:
    row = session.get(VehicleStateRow, vehicle_pk)
    if row is None:
        row = VehicleStateRow(vehicle_pk=vehicle_pk)
        session.add(row)
    if position is not None:
        row.last_lat, row.last_lng = float(position[0]), float(position[1])
    row.state = str(snap.state)
    row.last_at = snap.last_at
    row.last_temp_f = snap.last_temp_f
    row.excursion_started_at = snap.excursion_started_at
    row.excursion_seconds = snap.excursion_seconds
    row.peak_f = snap.peak_f
    row.alert_opened_at = snap.alert_opened_at
    row.no_signal_at = snap.no_signal_at
    row.recent = json.dumps([round(value, 2) for value in snap.recent])
    session.flush()


def record(
    session: Session,
    event: engine.EngineEvent,
    *,
    vehicle_pk: int,
    alert_key: str,
    actor: str = "system",
    note: str | None = None,
) -> AlertEvent:
    """Append one event to the alert's chain. The only write path for `alert_events`."""
    payload = {
        "alert_key": alert_key,
        "vehicle_pk": vehicle_pk,
        "kind": event.kind,
        "at": event.at,
        "actor": actor,
        "note": note,
        "detail": event.detail,
    }
    prev = head_hash(session, AlertEvent)
    row = AlertEvent(
        alert_key=alert_key,
        vehicle_pk=vehicle_pk,
        kind=event.kind,
        at=event.at,
        actor=actor,
        note=note,
        payload=json.dumps(event.detail, sort_keys=True, default=str),
        prev_hash=prev,
        row_hash=chain_hash(payload, prev),
    )
    session.add(row)
    session.flush()
    return row


@dataclass(frozen=True)
class AlertView:
    alert_key: str
    vehicle_id: str
    vehicle_pk: int
    status: str
    state: str
    opened_at: datetime
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    temp_f: float | None = None
    minutes: float | None = None
    ack_note: str | None = None
    resolve_note: str | None = None
    sms: list[str] = field(default_factory=list)


def _events_for(session: Session, alert_key: str) -> list[AlertEvent]:
    return list(
        session.execute(
            select(AlertEvent).where(AlertEvent.alert_key == alert_key).order_by(AlertEvent.id)
        ).scalars()
    )


def _number(value: object) -> float | None:
    """A JSON detail field as a number, or None - never a crash on a hand-written row."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _detail(event: AlertEvent) -> dict[str, object]:
    try:
        parsed = json.loads(event.payload or "{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _view(events: list[AlertEvent], vehicle: Vehicle | None) -> AlertView:
    opened = next((event for event in events if event.kind == engine.ALERT_OPENED), None)
    if opened is None:
        raise AlertNotFound("alert has no opening event")
    acknowledged = next((event for event in events if event.kind == "acknowledged"), None)
    resolved = next((event for event in events if event.kind == "resolved"), None)
    status = "resolved" if resolved is not None else "acknowledged" if acknowledged else "opened"
    detail = _detail(opened)
    minutes = _number(detail.get("excursion_minutes"))
    if minutes is None:
        seconds = _number(detail.get("excursion_seconds"))
        minutes = seconds / 60.0 if seconds is not None else None
    return AlertView(
        alert_key=opened.alert_key,
        vehicle_id=vehicle.vehicle_id if vehicle is not None else str(opened.vehicle_pk),
        vehicle_pk=opened.vehicle_pk,
        status=status,
        state=str(detail.get("state") or engine.ALERT),
        opened_at=engine.aware(opened.at),
        acknowledged_at=(
            engine.aware(acknowledged.at) if acknowledged is not None else None
        ),
        resolved_at=engine.aware(resolved.at) if resolved is not None else None,
        temp_f=_number(detail.get("temp_f")),
        minutes=minutes,
        ack_note=acknowledged.note if acknowledged is not None else None,
        resolve_note=resolved.note if resolved is not None else None,
        sms=[event.kind for event in events if event.kind in {"sms_sent", "sms_failed"}],
    )


def get_alert(session: Session, alert_key: str) -> AlertView:
    events = _events_for(session, alert_key)
    if not events:
        raise AlertNotFound(f"no alert {alert_key!r}")
    return _view(events, session.get(Vehicle, events[0].vehicle_pk))


def state_of(session: Session, vehicle_pk: int) -> str:
    row = session.get(VehicleStateRow, vehicle_pk)
    return str(row.state) if row is not None else engine.OK


def evaluate_reading(
    session: Session,
    vehicle: Vehicle,
    reading: engine.Reading,
    cfg: ThresholdConfig,
    gateway: SmsGateway | None = None,
    extra_recipients: list[str] | None = None,
    position: tuple[float, float] | None = None,
) -> list[AlertEvent]:
    """Run the rule for one reading and persist whatever it decided. Idempotent upstream."""
    snapshot = load_snapshot(session, vehicle.id)
    events = engine.step(snapshot, reading, cfg)
    save_snapshot(session, vehicle.id, snapshot, position)
    if not events:
        # The cursor is the engine's memory: a quiet reading still has to be remembered,
        # or the next reading starts the clock from zero and the excursion never adds up.
        session.commit()
        return []
    key = alert_key_for(vehicle, snapshot.excursion_started_at or reading.at)
    written = [record(session, event, vehicle_pk=vehicle.id, alert_key=key) for event in events]
    for event in events:
        if event.kind == engine.ALERT_OPENED:
            written.extend(
                _send_sms(session, vehicle, key, event, gateway, extra_recipients or [])
            )
    session.commit()
    return written


def _send_sms(
    session: Session,
    vehicle: Vehicle,
    alert_key: str,
    event: engine.EngineEvent,
    gateway: SmsGateway | None,
    extra_recipients: list[str],
) -> list[AlertEvent]:
    """One SMS per alert, to the driver and the on-call dispatchers, recorded either way."""
    if gateway is None:
        return []
    recipients = normalise_numbers([vehicle.driver_phone or "", *extra_recipients])
    if not recipients:
        failed = engine.EngineEvent("sms_failed", event.at, {"reason": "no recipient number"})
        return [record(session, failed, vehicle_pk=vehicle.id, alert_key=alert_key)]
    body = alert_body(
        vehicle.vehicle_id,
        _number(event.detail.get("temp_f")) or 0.0,
        _number(event.detail.get("excursion_minutes")) or 0.0,
        _number(event.detail.get("threshold_f")) or 38.0,
    )
    written: list[AlertEvent] = []
    for number in recipients:
        result = gateway.send(number, body)
        if result.ok:
            outcome = engine.EngineEvent(
                "sms_sent", event.at, {"to": _mask(number), "provider_id": result.provider_id}
            )
        else:
            outcome = engine.EngineEvent(
                "sms_failed", event.at, {"to": _mask(number), "error": result.error}
            )
        written.append(record(session, outcome, vehicle_pk=vehicle.id, alert_key=alert_key))
    return written


def _mask(number: str) -> str:
    """The audit row says a message went out without printing a customer's phone number."""
    digits = "".join(ch for ch in number if ch.isdigit())
    return f"***{digits[-4:]}" if len(digits) >= 4 else "***"


def sweep_stale(
    session: Session,
    vehicle: Vehicle,
    at: datetime,
    cfg: ThresholdConfig,
) -> list[AlertEvent]:
    """No reading for a while is not "in range": mark STALE and raise NO_SIGNAL once."""
    snapshot = load_snapshot(session, vehicle.id)
    events = engine.tick(snapshot, at, cfg)
    save_snapshot(session, vehicle.id, snapshot)
    if not events:
        return []
    key = alert_key_for(vehicle, snapshot.no_signal_at or at)
    written = [record(session, event, vehicle_pk=vehicle.id, alert_key=key) for event in events]
    session.commit()
    return written


def acknowledge(
    session: Session, alert_key: str, note: str, actor: str, at: datetime
) -> AlertView:
    """Acknowledge once, with a note. A second acknowledgement is a conflict, not an edit."""
    clean = check_note(note)
    events = _events_for(session, alert_key)
    if not events:
        raise AlertNotFound(f"no alert {alert_key!r}")
    view = _view(events, session.get(Vehicle, events[0].vehicle_pk))
    if view.status == "resolved":
        raise AlertConflict("this alert is already resolved")
    if view.status == "acknowledged":
        raise AlertConflict("this alert is already acknowledged")
    record(
        session,
        engine.EngineEvent("acknowledged", at, {"note_chars": len(clean)}),
        vehicle_pk=view.vehicle_pk,
        alert_key=alert_key,
        actor=actor,
        note=clean,
    )
    session.commit()
    return _view(_events_for(session, alert_key), session.get(Vehicle, view.vehicle_pk))


def resolve(
    session: Session,
    alert_key: str,
    note: str,
    actor: str,
    at: datetime,
    cfg: ThresholdConfig,
    force: bool = False,
) -> AlertView:
    """Close an alert — except while the van is still warm, unless someone owns the exception."""
    clean = check_note(note)
    events = _events_for(session, alert_key)
    if not events:
        raise AlertNotFound(f"no alert {alert_key!r}")
    view = _view(events, session.get(Vehicle, events[0].vehicle_pk))
    if view.status == "resolved":
        raise AlertConflict("this alert is already resolved")
    snapshot = load_snapshot(session, view.vehicle_pk)
    if not force and snapshot.last_temp_f is not None and snapshot.last_temp_f > cfg.alert_f:
        raise StillExcursing(
            f"the vehicle is still at {snapshot.last_temp_f:.1f} F; pass force=true to "
            "resolve anyway (the exception is recorded)"
        )
    record(
        session,
        engine.EngineEvent("resolved", at, {"note_chars": len(clean), "forced": force}),
        vehicle_pk=view.vehicle_pk,
        alert_key=alert_key,
        actor=actor,
        note=clean,
    )
    session.commit()
    return _view(_events_for(session, alert_key), session.get(Vehicle, view.vehicle_pk))


def list_alerts(session: Session, status: str = "active") -> list[AlertView]:
    """`active` is anything not resolved; `all` is the whole record, newest first."""
    keys = list(session.execute(select(AlertEvent.alert_key).distinct()).scalars())
    views: list[AlertView] = []
    for key in keys:
        events = _events_for(session, key)
        if not events:
            continue
        vehicle = session.get(Vehicle, events[0].vehicle_pk)
        try:
            view = _view(events, vehicle)
        except AlertNotFound:
            continue
        if status == "active" and view.status == "resolved":
            continue
        views.append(view)
    views.sort(key=lambda view: view.opened_at, reverse=True)
    return views
