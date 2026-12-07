"""One hash chain per append-only table: row_hash = SHA-256(previous hash + canonical fields).

A chain does not prevent an edit by someone with database access; it makes one detectable,
which is the property FSMA record-keeping actually needs.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session


def canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def digest(prev_hash: str, payload: Mapping[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical(payload)).encode("utf-8")).hexdigest()


def link(session: Session, model: Any, payload: Mapping[str, Any]) -> tuple[str, str]:
    """Return (prev_hash, row_hash) for the next row of `model`'s chain."""
    session.flush()
    prev = (
        session.execute(
            select(model.row_hash).order_by(model.id.desc()).limit(1)
        ).scalar_one_or_none()
        or ""
    )
    return prev, digest(prev, payload)


def head_hash(session: Session, model: Any) -> str:
    """The hash of the newest row in this table's chain ("" for the first row)."""
    session.flush()
    return (
        session.execute(
            select(model.row_hash).order_by(model.id.desc()).limit(1)
        ).scalar_one_or_none()
        or ""
    )


def chain_hash(payload: Mapping[str, Any], prev_hash: str) -> str:
    """The row hash for a payload that follows `prev_hash`."""
    return digest(prev_hash, payload)


def pod_payload(pod: Any) -> dict[str, Any]:
    """The canonical form of a POD row, shared by the write path, the chain check and exports.

    `at` is an ISO string rather than a datetime on purpose: SQLite drops tzinfo on the way
    back, so hashing the live object would prove a different string than the row stores.
    """
    at = pod.at if pod.at.tzinfo is not None else pod.at.replace(tzinfo=UTC)
    return {
        "at": at.isoformat(),
        "shipment_id": pod.shipment_id,
        "stop_id": pod.stop_id,
        "driver_id": pod.driver_id,
        "recipient_name": pod.recipient_name,
        "signature_hash": pod.signature_hash,
        "photo_hash": pod.photo_hash,
        "lat": pod.lat,
        "lng": pod.lng,
    }


def write_audit(
    session: Session,
    *,
    actor: str,
    action: str,
    target: str = "",
    detail: Mapping[str, Any] | None = None,
) -> Any:
    """Append one row to `audit_log`, chained like the evidence tables.

    Callers flush or commit as their transaction needs; this only builds the row so the
    hash link is computed against the same session that will write it.
    """
    from datetime import UTC, datetime

    from ..models import AuditLog

    at = datetime.now(UTC)
    body = dict(detail or {})
    payload = {"at": at, "actor": actor, "action": action, "target": target, "detail": body}
    prev = head_hash(session, AuditLog)
    row = AuditLog(
        at=at,
        actor=actor,
        action=action,
        target=target,
        detail=json.dumps(body, sort_keys=True, default=str),
        prev_hash=prev,
        row_hash=chain_hash(payload, prev),
    )
    session.add(row)
    return row
