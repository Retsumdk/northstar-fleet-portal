"""Recompute every hash chain and name the first row that does not link.

The append-only triggers stop the application from rewriting evidence; the chain is what
catches a rewrite made with direct database access. One chain per table, in id order.

Each payload builder here must reproduce exactly the mapping the write path hashed —
`alerts.service.record`, `ingest.samsara`, `imports.vehicles`, `driver.proof_of_delivery`
and `audit.chain.write_audit`. The tests in `tests/test_audit_chain.py` prove that by
tampering with a stored row and expecting its id back, and by re-verifying a clean database.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..engine.thresholds import aware
from ..models import AlertEvent, AuditLog, PodRecord, QuarantineEvent, TelemetryReading
from .chain import chain_hash, pod_payload


def telemetry_payload(row: TelemetryReading) -> dict[str, Any]:
    return {
        "event_id": row.event_id,
        "vehicle_pk": row.vehicle_pk,
        "device_ts": aware(row.device_ts),
        "temp_c": row.temp_c,
        "temp_f": row.temp_f,
        "setpoint_c": row.setpoint_c,
        "lat": row.lat,
        "lng": row.lng,
        "speed_mph": row.speed_mph,
    }


def quarantine_payload(row: QuarantineEvent) -> dict[str, Any]:
    return {
        "raw_body_hash": row.raw_body_hash,
        "vehicle_ref": row.vehicle_ref,
        "event_id": row.event_id,
        "reason": row.reason,
        "payload": row.payload,
    }


def alert_payload(row: AlertEvent) -> dict[str, Any]:
    return {
        "alert_key": row.alert_key,
        "vehicle_pk": row.vehicle_pk,
        "kind": row.kind,
        "at": aware(row.at),
        "actor": row.actor,
        "note": row.note,
        "detail": _json(row.payload),
    }


def audit_payload(row: AuditLog) -> dict[str, Any]:
    return {
        "at": aware(row.at),
        "actor": row.actor,
        "action": row.action,
        "target": row.target,
        "detail": _json(row.detail),
    }


def _json(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:  # a corrupted detail still has to be verifiable, not fatal
        return {"_unparseable": raw or ""}
    return parsed if isinstance(parsed, dict) else {"_value": parsed}


@dataclass(frozen=True)
class ChainSpec:
    table: str
    model: Any
    payload: Callable[[Any], dict[str, Any]]


CHAINS: tuple[ChainSpec, ...] = (
    ChainSpec("telemetry_readings", TelemetryReading, telemetry_payload),
    ChainSpec("alert_events", AlertEvent, alert_payload),
    ChainSpec("pod_records", PodRecord, pod_payload),
    ChainSpec("quarantine_events", QuarantineEvent, quarantine_payload),
    ChainSpec("audit_log", AuditLog, audit_payload),
)

# table name -> the canonical form its rows were hashed from, for callers that hold a table
# name rather than a ChainSpec (retention archives rows this way before it removes them).
CHAIN_PAYLOADS: dict[str, Callable[[Any], dict[str, Any]]] = {
    spec.table: spec.payload for spec in CHAINS
}


@dataclass(frozen=True)
class ChainResult:
    table: str
    rows: int
    ok: bool
    first_bad_id: int | None = None
    reason: str = ""
    prefix_archived: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "rows": self.rows,
            "ok": self.ok,
            "first_bad_row": self.first_bad_id,
            "reason": self.reason,
            "prefix_archived": self.prefix_archived,
        }


def verify_chain(
    session: Session, spec: ChainSpec, *, genesis: bool = True
) -> ChainResult:
    """Walk one table's chain oldest first. The first row that fails is named and returned.

    `genesis=False` accepts a chain whose oldest rows were removed by a recorded retention
    purge: verification then starts at the oldest surviving row for as long as the prefix it
    points back to is the one the purge archived (that boundary is recorded in `audit_log`).
    The result says so, so "verified" never quietly means "verified from partway through".
    """
    previous = ""
    seen = 0
    first = True
    rows = session.execute(select(spec.model).order_by(spec.model.id)).scalars()
    for row in rows:
        seen += 1
        if first and not genesis:
            previous = row.prev_hash
        first = False
        expected = chain_hash(spec.payload(row), previous)
        if row.prev_hash != previous:
            return ChainResult(
                spec.table,
                seen,
                False,
                int(row.id),
                f"row {row.id} links to {row.prev_hash[:12] or '(empty)'} "
                f"but the row before it ends at {previous[:12] or '(empty)'}",
            )
        if row.row_hash != expected:
            return ChainResult(
                spec.table,
                seen,
                False,
                int(row.id),
                f"row {row.id} hashes to {expected[:16]}… from its stored fields, "
                f"but the row carries {row.row_hash[:16]}… — the row was changed after it "
                "was written",
            )
        previous = row.row_hash
    return ChainResult(spec.table, seen, True, prefix_archived=not genesis)


def verify_all(
    session: Session,
    tables: Iterable[str] | None = None,
    *,
    prefix_lost: Iterable[str] = (),
) -> list[ChainResult]:
    """Check every chain, accepting a purged prefix only where a purge recorded the gap."""
    wanted = set(tables) if tables is not None else None
    lost = set(prefix_lost)
    return [
        verify_chain(session, spec, genesis=spec.table not in lost)
        for spec in CHAINS
        if wanted is None or spec.table in wanted
    ]


def overall_ok(results: Iterable[ChainResult]) -> bool:
    return all(result.ok for result in results)


def verify_evidence_rows(
    rows: Iterable[tuple[str, int, str, str, dict[str, Any]]],
) -> tuple[bool, int | None, str]:
    """Re-check exported rows standing alone: does each stored hash follow from its own fields?

    `rows` are `(table, row_id, prev_hash, row_hash, payload)`. This is what a recipient runs
    against a CSV or a JSON record they were sent, with no access to the database.
    """
    for index, (table, row_id, prev_hash, row_hash, payload) in enumerate(rows):
        expected = chain_hash(payload, prev_hash)
        if expected != row_hash:
            return (
                False,
                index,
                f"{table} row {row_id} hashes to {expected[:16]}… from the exported fields, "
                f"not the {row_hash[:16]}… it carries",
            )
    return True, None, ""


__all__ = [
    "CHAINS",
    "CHAIN_PAYLOADS",
    "ChainResult",
    "ChainSpec",
    "alert_payload",
    "audit_payload",
    "overall_ok",
    "quarantine_payload",
    "telemetry_payload",
    "verify_all",
    "verify_chain",
    "verify_evidence_rows",
]
