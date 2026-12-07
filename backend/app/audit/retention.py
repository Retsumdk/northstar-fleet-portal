"""24-month retention: nothing is purgeable before it, and a purge is archived before it happens.

FSMA record-keeping (DESIGN §0.13) is the reason this module exists as a guard rather than a cron
job: the expensive mistake is not forgetting to delete old data, it is deleting evidence you were
still required to keep. So the check is arithmetic, it happens before anything is written, and it
is a refusal — not a warning — when the requested cut-off lands inside `RETENTION_MONTHS`.

A permitted purge is still not a silent delete. The rows going out are written first as JSONL
with their stored hashes, the archive is fingerprinted, and only then are the append-only
triggers dropped for the length of one transaction and the rows removed. The archive path, its
fingerprint and the reason are appended to `audit_log`, which is the only place that can explain
the gap afterwards.

Calendar months, not 30-day blocks: 24 months before 2026-12-07 is 2024-12-07, and a leap day
clamps to the last day of the target month rather than sliding into March.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, select, text
from sqlalchemy.orm import Session

from ..db import append_only_tables, trigger_statements
from ..models import AlertEvent, AuditLog, PodRecord, QuarantineEvent, TelemetryReading
from .chain import canonical
from .verify import CHAIN_PAYLOADS

# (table name, model, time column) — the five chained tables, in the order they are archived.
EVIDENCE: list[tuple[str, Any, str]] = [
    ("telemetry_readings", TelemetryReading, "device_ts"),
    ("quarantine_events", QuarantineEvent, "received_at"),
    ("alert_events", AlertEvent, "at"),
    ("pod_records", PodRecord, "at"),
    ("audit_log", AuditLog, "at"),
]


class RetentionRefused(Exception):
    """A purge that would destroy records still inside the retention window."""

    def __init__(self, earliest: datetime, requested: datetime, months: int) -> None:
        self.earliest = earliest
        self.requested = requested
        self.months = months
        super().__init__(
            f"retention is {months} months: the earliest date you may purge before is "
            f"{earliest.date().isoformat()}, and this request asks for "
            f"{requested.date().isoformat()}"
        )


def months_before(now: datetime, months: int) -> datetime:
    """The same clock time `months` calendar months earlier, clamped to the month's length."""
    if months <= 0:
        raise ValueError("retention months must be positive")
    total = (now.year * 12 + (now.month - 1)) - months
    year, month = divmod(total, 12)
    month += 1
    days = [31, 29 if _leap(year) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return now.replace(year=year, month=month, day=min(now.day, days))


def _leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


@dataclass(frozen=True)
class PurgePlan:
    before: datetime
    counts: dict[str, int] = field(default_factory=dict)
    total: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "before": self.before.astimezone(UTC).isoformat(),
            "counts": dict(self.counts),
            "total": self.total,
        }


def plan(session: Session, before: datetime, *, now: datetime, months: int) -> PurgePlan:
    """Count what a purge would remove — and refuse if the cut-off is inside the window."""
    earliest = months_before(now, months)
    if before > earliest:
        raise RetentionRefused(earliest, before, months)
    counts: dict[str, int] = {}
    total = 0
    for name, model, column in EVIDENCE:
        stamp = getattr(model, column)
        rows = session.execute(select(model.id).where(stamp < before)).scalars().all()
        counts[name] = len(rows)
        total += len(rows)
    return PurgePlan(before=before, counts=counts, total=total)


def _rows(session: Session, model: Any, column: str, before: datetime) -> Iterable[Any]:
    return session.execute(
        select(model).where(getattr(model, column) < before).order_by(model.id)
    ).scalars()


def archive(rows: dict[str, list[dict[str, Any]]], root: Path, stamp: datetime) -> tuple[Path, str]:
    """Write one JSONL file per table and a manifest; return the directory and its fingerprint."""
    target = root / f"retention-{stamp.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    target.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    manifest: dict[str, Any] = {"archived_at": stamp.astimezone(UTC).isoformat(), "tables": {}}
    for name in sorted(rows):
        body = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows[name])
        encoded = body.encode("utf-8")
        (target / f"{name}.jsonl").write_bytes(encoded)
        table_hash = hashlib.sha256(encoded).hexdigest()
        digest.update(name.encode() + b"\0" + encoded)
        manifest["tables"][name] = {
            "rows": len(rows[name]),
            "bytes": len(encoded),
            "sha256": table_hash,
        }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return target, digest.hexdigest()


def _archive_payload(name: str, row: Any) -> dict[str, Any]:
    payload_fn = CHAIN_PAYLOADS[name]
    return {
        "row_id": row.id,
        "prev_hash": row.prev_hash,
        "row_hash": row.row_hash,
        "payload": json.loads(canonical(payload_fn(row))),
    }


def purge(
    session: Session,
    engine: Engine,
    *,
    before: datetime,
    reason: str,
    actor: str,
    now: datetime,
    months: int,
    archive_root: Path,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Refuse, plan or perform a purge — in that order, and never without a reason on record."""
    clean = (reason or "").strip()
    if len(clean) < 10:
        raise ValueError("a purge needs a recorded reason of at least 10 characters")
    work = plan(session, before, now=now, months=months)
    if dry_run:
        return {"dry_run": True, **work.as_dict(), "archive": None, "archive_sha256": None}

    gathered: dict[str, list[dict[str, Any]]] = {}
    for name, model, column in EVIDENCE:
        entries = [_archive_payload(name, row) for row in _rows(session, model, column, before)]
        if entries:
            gathered[name] = entries
    target, fingerprint = archive(gathered, archive_root, now)

    # One transaction on the session's own connection: the guard comes off, the rows go, and
    # the guard goes straight back on. Doing it on a second connection would deadlock SQLite
    # against the write transaction this session already holds.
    dialect = engine.dialect.name
    conn = session.connection()
    for name, _model, _column in EVIDENCE:
        conn.execute(text(_drop_statement(dialect, name)))
    for _name, model, column in EVIDENCE:
        session.execute(delete(model).where(getattr(model, column) < before))
    for statement in trigger_statements(dialect, append_only_tables()):
        conn.execute(text(statement))
    session.flush()
    session.commit()

    payload = {
        "before": before.astimezone(UTC).isoformat(),
        "reason": clean,
        "counts": work.counts,
        "archive": str(target),
        "archive_sha256": fingerprint,
    }
    from ..audit.chain import write_audit

    write_audit(session, actor=actor, action="retention.purge", target="evidence", detail=payload)
    session.commit()
    return {
        "dry_run": False,
        **work.as_dict(),
        "archive": str(target),
        "archive_sha256": fingerprint,
    }


def _drop_statement(dialect: str, table: str) -> str:
    """The one statement that lifts this table's append-only guard, for one dialect."""
    if dialect == "sqlite":
        return f"DROP TRIGGER IF EXISTS {table}_no_delete"
    if dialect == "postgresql":
        return f"DROP TRIGGER IF EXISTS {table}_no_change ON {table}"
    raise RuntimeError(f"append-only guard not implemented for dialect {dialect!r}")


def purged_tables(session: Session) -> set[str]:
    """Which evidence tables already lost their oldest rows to a recorded purge."""
    found: set[str] = set()
    for row in session.execute(
        select(AuditLog).where(AuditLog.action == "retention.purge")
    ).scalars():
        try:
            detail = json.loads(row.detail or "{}")
        except json.JSONDecodeError:  # pragma: no cover - detail is written by this module
            continue
        for name, count in (detail.get("counts") or {}).items():
            if count:
                found.add(str(name))
    return found


__all__ = [
    "EVIDENCE",
    "PurgePlan",
    "RetentionRefused",
    "archive",
    "months_before",
    "plan",
    "purge",
    "purged_tables",
]
