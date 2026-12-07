"""One shipment's evidence, gathered once and rendered as JSON, CSV or a printable page.

A shipment is one vehicle's route run on one shift (DESIGN §0.13). Its record is therefore the
readings that arrived for that vehicle between the shift opening and the shipment closing, every
alert event for that vehicle in the same window — including the dispatcher's acknowledgements and
their notes — every proof of delivery on its stops, and the audit rows that speak about the
shipment. Nothing is looked up by guesswork: the window and the vehicle come from the shipment's
own shift row.

The bundle carries each row's stored `prev_hash` / `row_hash` and its canonical payload, so a
recipient can recompute every hash without this server (`verify_evidence_rows`), and a
`bundle_hash` over the whole set, so a file that was edited after it was produced is detectable
as one file rather than row by row.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit.chain import canonical, pod_payload
from ..audit.retention import purged_tables
from ..audit.verify import (
    CHAINS,
    ChainResult,
    alert_payload,
    audit_payload,
    overall_ok,
    telemetry_payload,
    verify_all,
    verify_evidence_rows,
)
from ..engine.thresholds import aware
from ..models import (
    AlertEvent,
    AuditLog,
    PodRecord,
    Shift,
    Shipment,
    Stop,
    TelemetryReading,
    User,
    Vehicle,
)
from .csv import ALERT, AUDIT, POD, READING, csv_document


class ShipmentNotFound(LookupError):
    """No shipment with that code."""


def _json_safe(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as a consumer sees it: datetimes already in their canonical string form."""
    loaded: dict[str, Any] = json.loads(canonical(payload))
    return loaded


@dataclass(frozen=True)
class EvidenceRow:
    table: str
    row_id: int
    prev_hash: str
    row_hash: str
    payload: dict[str, Any]
    summary: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "row_id": self.row_id,
            "prev_hash": self.prev_hash,
            "row_hash": self.row_hash,
            "payload": _json_safe(self.payload),
            "summary": self.summary,
        }


@dataclass(frozen=True)
class ShipmentBundle:
    shipment: Shipment
    shift: Shift
    vehicle: Vehicle
    driver: str
    stops: list[Stop]
    pods: list[PodRecord]
    readings: list[TelemetryReading]
    alerts: list[AlertEvent]
    audit_rows: list[AuditLog]
    opened_at: datetime
    window_end: datetime

    @property
    def code(self) -> str:
        return self.shipment.code

    def evidence(self) -> list[EvidenceRow]:
        """Every exported row, in one stable order: readings, alerts, PODs, then audit."""
        rows: list[EvidenceRow] = []
        for reading in self.readings:
            rows.append(
                EvidenceRow(
                    READING,
                    reading.id,
                    reading.prev_hash,
                    reading.row_hash,
                    telemetry_payload(reading),
                    f"{aware(reading.device_ts).strftime('%Y-%m-%d %H:%M:%S')} "
                    f"{float(reading.temp_f):.1f} F",
                )
            )
        for event in self.alerts:
            rows.append(
                EvidenceRow(
                    ALERT,
                    event.id,
                    event.prev_hash,
                    event.row_hash,
                    alert_payload(event),
                    f"{event.kind} by {event.actor}" + (f" — {event.note}" if event.note else ""),
                )
            )
        for pod in self.pods:
            rows.append(
                EvidenceRow(
                    POD,
                    pod.id,
                    pod.prev_hash,
                    pod.row_hash,
                    pod_payload(pod),
                    f"signed by {pod.recipient_name}",
                )
            )
        for entry in self.audit_rows:
            rows.append(
                EvidenceRow(
                    AUDIT,
                    entry.id,
                    entry.prev_hash,
                    entry.row_hash,
                    audit_payload(entry),
                    f"{entry.action} {entry.target}".strip(),
                )
            )
        return rows


def row_detail(table: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The human columns beside one evidence row: when it happened, and what it says.

    A reader of the JSON or CSV should not have to know each table's canonical shape to see the
    temperature, the acknowledgement note or the signature fingerprint.
    """
    at = str(
        payload.get("device_ts")
        or payload.get("at")
        or payload.get("received_at")
        or ""
    )
    if table == READING:
        return at, {
            "vehicle_pk": payload.get("vehicle_pk"),
            "temp_c": payload.get("temp_c"),
            "temp_f": payload.get("temp_f"),
            "setpoint_c": payload.get("setpoint_c"),
            "lat": payload.get("lat"),
            "lng": payload.get("lng"),
            "speed_mph": payload.get("speed_mph"),
            "event_id": payload.get("event_id"),
        }
    if table == ALERT:
        return at, {
            "alert_key": payload.get("alert_key"),
            "kind": payload.get("kind"),
            "actor": payload.get("actor"),
            "note": payload.get("note"),
        }
    if table == POD:
        return at, {
            "stop_id": payload.get("stop_id"),
            "recipient_name": payload.get("recipient_name"),
            "signature_hash": payload.get("signature_hash"),
            "photo_hash": payload.get("photo_hash"),
        }
    return at, {
        "actor": payload.get("actor"),
        "action": payload.get("action"),
        "target": payload.get("target"),
    }


def _driver_name(session: Session, shift: Shift) -> str:
    user = session.get(User, shift.driver_id)
    return user.name if user is not None else ""


def _wanted_audit(
    entry: AuditLog, shipment: Shipment, vehicle: Vehicle, stop_ids: set[int]
) -> bool:
    if entry.target in {vehicle.vehicle_id, *[str(stop_id) for stop_id in stop_ids]}:
        return True
    return shipment.code in (entry.detail or "")


def load_bundle(session: Session, code: str, *, now: datetime | None = None) -> ShipmentBundle:
    shipment = session.execute(
        select(Shipment).where(Shipment.code == code.strip())
    ).scalar_one_or_none()
    if shipment is None:
        raise ShipmentNotFound(f"no shipment {code!r}")
    shift = session.get(Shift, shipment.shift_id)
    if shift is None:  # pragma: no cover - a shipment always has a shift by FK
        raise ShipmentNotFound(f"shipment {code!r} has no shift")
    vehicle = session.get(Vehicle, shift.vehicle_pk)
    if vehicle is None:  # pragma: no cover - a shift always has a vehicle by FK
        raise ShipmentNotFound(f"shipment {code!r} has no vehicle")
    stops = list(
        session.execute(
            select(Stop).where(Stop.shipment_id == shipment.id).order_by(Stop.seq, Stop.id)
        ).scalars()
    )
    pods = list(
        session.execute(
            select(PodRecord).where(PodRecord.shipment_id == shipment.id).order_by(PodRecord.id)
        ).scalars()
    )
    opened_at = aware(shift.started_at)
    closed = shift.ended_at or shipment.closed_at
    window_end = aware(closed) if closed is not None else aware(now or datetime.now(UTC))
    readings = list(
        session.execute(
            select(TelemetryReading)
            .where(
                TelemetryReading.vehicle_pk == vehicle.id,
                TelemetryReading.device_ts >= opened_at,
                TelemetryReading.device_ts <= window_end,
            )
            .order_by(TelemetryReading.device_ts, TelemetryReading.id)
        ).scalars()
    )
    alerts = list(
        session.execute(
            select(AlertEvent)
            .where(
                AlertEvent.vehicle_pk == vehicle.id,
                AlertEvent.at >= opened_at,
                AlertEvent.at <= window_end,
            )
            .order_by(AlertEvent.id)
        ).scalars()
    )
    stop_ids = {stop.id for stop in stops}
    audit_rows = [
        entry
        for entry in session.execute(
            select(AuditLog)
            .where(AuditLog.at >= opened_at, AuditLog.at <= window_end)
            .order_by(AuditLog.id)
        ).scalars()
        if _wanted_audit(entry, shipment, vehicle, stop_ids)
    ]
    return ShipmentBundle(
        shipment=shipment,
        shift=shift,
        vehicle=vehicle,
        driver=_driver_name(session, shift),
        stops=stops,
        pods=pods,
        readings=readings,
        alerts=alerts,
        audit_rows=audit_rows,
        opened_at=opened_at,
        window_end=window_end,
    )


def bundle_hash(evidence: list[dict[str, Any]]) -> str:
    body = canonical(evidence)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def manifest_for(
    bundle: ShipmentBundle,
    rows: list[EvidenceRow],
    *,
    chain_results: list[ChainResult],
    generated_by: str,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    stamp = (generated_at or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    bad = next((result for result in chain_results if not result.ok), None)
    evidence = [row.as_dict() for row in rows]
    return {
        "kind": "northstar.shipment-record/1",
        "shipment": bundle.shipment.code,
        "vehicle": bundle.vehicle.vehicle_id,
        "driver": bundle.driver,
        "window": {
            "from": bundle.opened_at.astimezone(UTC).isoformat(),
            "to": bundle.window_end.astimezone(UTC).isoformat(),
        },
        "generated_at": stamp,
        "generated_by": generated_by,
        "counts": {
            "readings": len(bundle.readings),
            "alert_events": len(bundle.alerts),
            "pods": len(bundle.pods),
            "stops": len(bundle.stops),
            "audit_rows": len(bundle.audit_rows),
            "evidence_rows": len(evidence),
        },
        "chain_ok": overall_ok(chain_results),
        "chain_first_bad": (
            f"{bad.table} row {bad.first_bad_id}: {bad.reason}" if bad else None
        ),
        "chains_checked": [result.as_dict() for result in chain_results],
        "bundle_hash": bundle_hash(evidence),
    }


def build_shipment_document(session: Session, code: str, *, actor: str) -> dict[str, Any]:
    """The JSON record: manifest first, then every row with its stored hashes and payload."""
    bundle = load_bundle(session, code)
    rows = bundle.evidence()
    chains = verify_all(
        session, [spec.table for spec in CHAINS], prefix_lost=purged_tables(session)
    )
    manifest = manifest_for(bundle, rows, chain_results=chains, generated_by=actor)
    return {"manifest": manifest, "evidence": [row.as_dict() for row in rows]}


# The six keys the fingerprint was taken over. A later export shape may carry human columns
# beside them (`at`, `detail`), so the projection drops everything else before hashing rather
# than letting a presentation field break a record's fingerprint.
EVIDENCE_KEYS = ("table", "row_id", "prev_hash", "row_hash", "payload", "summary")


def canonical_evidence(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: item.get(key) for key in EVIDENCE_KEYS} for item in evidence]


def verify_document(document: dict[str, Any]) -> tuple[bool, str]:
    """Re-verify a record on its own: the file's fingerprint, then each row's stored hash."""
    manifest = document.get("manifest") or {}
    evidence = document.get("evidence") or []
    counted = manifest.get("counts", {}).get("evidence_rows")
    if counted != len(evidence):
        return False, f"the manifest counts {counted} rows; the file carries {len(evidence)}"
    if bundle_hash(canonical_evidence(evidence)) != manifest.get("bundle_hash"):
        return False, "the rows no longer match the fingerprint taken when this file was produced"
    rows = [
        (
            str(item.get("table", "")),
            int(item.get("row_id", 0)),
            str(item.get("prev_hash", "")),
            str(item.get("row_hash", "")),
            dict(item.get("payload") or {}),
        )
        for item in evidence
    ]
    ok, _index, reason = verify_evidence_rows(rows)
    if not ok:
        return False, reason
    return True, f"{len(rows)} rows re-verified against their stored hashes"


def shipment_csv(bundle: ShipmentBundle, manifest: dict[str, Any]) -> str:
    return csv_document(manifest, bundle.evidence())


def range_csv(
    session: Session,
    start: datetime,
    end: datetime,
    *,
    corridor: str | None = None,
) -> str:
    """Every reading in a window, one row per reading, ready for a spreadsheet."""
    query = (
        select(TelemetryReading, Vehicle)
        .join(Vehicle, Vehicle.id == TelemetryReading.vehicle_pk)
        .where(TelemetryReading.device_ts >= start, TelemetryReading.device_ts <= end)
        .order_by(TelemetryReading.device_ts, TelemetryReading.id)
    )
    if corridor:
        query = query.where(Vehicle.corridor == corridor)
    lines = [
        "received_at,device_ts,vehicle_id,corridor,temp_c,temp_f,setpoint_c,lat,lng,speed_mph,"
        "event_id,prev_hash,row_hash"
    ]
    for reading, vehicle in session.execute(query):
        lines.append(
            ",".join(
                [
                    _stamp(reading.received_at),
                    _stamp(reading.device_ts),
                    _cell(vehicle.vehicle_id),
                    _cell(vehicle.corridor),
                    _num(reading.temp_c),
                    _num(reading.temp_f),
                    _num(reading.setpoint_c),
                    _num(reading.lat),
                    _num(reading.lng),
                    _num(reading.speed_mph),
                    _cell(reading.event_id),
                    reading.prev_hash,
                    reading.row_hash,
                ]
            )
        )
    return "\n".join(lines) + "\n"


def _cell(value: str) -> str:
    text = str(value)
    if any(ch in text for ch in [",", '"', "\n"]):
        return '"' + text.replace('"', '""') + '"'
    return text


def _num(value: float | None) -> str:
    return "" if value is None else f"{float(value):.4f}".rstrip("0").rstrip(".")


def _stamp(value: datetime | None) -> str:
    if value is None:
        return ""
    return aware(value).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = [
    "EvidenceRow",
    "ShipmentBundle",
    "ShipmentNotFound",
    "build_shipment_document",
    "EVIDENCE_KEYS",
    "bundle_hash",
    "canonical_evidence",
    "load_bundle",
    "manifest_for",
    "range_csv",
    "row_detail",
    "shipment_csv",
    "verify_document",
]
