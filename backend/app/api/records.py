"""The record room: chain verification, and the exports a fleet manager files.

Every route here answers from the same bundle `exports.bundle` builds, so the CSV, the PDF and
the JSON cannot disagree about what a shipment contains. Each one writes an `audit_log` row
before it answers — an export is an event in the record, not a side effect of one — and every
row carries the two hashes the database stored, which is what lets a recipient re-verify a file
without access to this server (DESIGN §0.13, §4).

Retention is the one write that removes evidence, so it is guarded twice: the arithmetic in
`audit.retention` refuses a cut-off inside 24 months, and the reason is required and recorded.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit.chain import write_audit
from ..audit.retention import RetentionRefused, purge, purged_tables
from ..audit.verify import CHAINS, overall_ok, verify_all
from ..exports.bundle import (
    ShipmentNotFound,
    load_bundle,
    manifest_for,
    range_csv,
)
from ..exports.csv import csv_document
from ..exports.service import shipment_json, shipment_pdf
from ..models import AuditLog, User
from ..schemas import PurgeRequest, RetentionReport
from .deps import get_session, require_user

router = APIRouter()

MAX_RANGE_DAYS = 366


def _attachment(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


def _bundle_or_404(session: Session, code: str) -> Any:
    try:
        return load_bundle(session, code)
    except ShipmentNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


def _record(
    session: Session, user: User, action: str, target: str, detail: dict[str, Any]
) -> None:
    write_audit(session, actor=user.email, action=action, target=target, detail=detail)
    session.commit()


@router.get("/exports/shipments/{code}.json")
def shipment_json_export(
    code: str,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> Response:
    bundle = _bundle_or_404(session, code)
    rows = bundle.evidence()
    chains = verify_all(
        session, [spec.table for spec in CHAINS], prefix_lost=purged_tables(session)
    )
    manifest = manifest_for(bundle, rows, chain_results=chains, generated_by=user.email)
    document = shipment_json(bundle, manifest)
    _record(
        session,
        user,
        "export.shipment",
        manifest["shipment"],
        {"format": "json", "rows": manifest["counts"]["evidence_rows"],
         "bundle_hash": manifest["bundle_hash"]},
    )
    return Response(
        content=json.dumps(document, indent=2, sort_keys=True),
        media_type="application/json",
        headers=_attachment(f"{manifest['shipment']}.json"),
    )


@router.get("/exports/shipments/{code}.csv")
def shipment_csv_export(
    code: str,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> Response:
    bundle = _bundle_or_404(session, code)
    rows = bundle.evidence()
    chains = verify_all(
        session, [spec.table for spec in CHAINS], prefix_lost=purged_tables(session)
    )
    manifest = manifest_for(bundle, rows, chain_results=chains, generated_by=user.email)
    body = csv_document(manifest, rows)
    _record(
        session,
        user,
        "export.shipment",
        bundle.code,
        {"format": "csv", "rows": len(rows), "bundle_hash": manifest["bundle_hash"]},
    )
    return Response(
        content=body, media_type="text/csv", headers=_attachment(f"{bundle.code}.csv")
    )


@router.get("/exports/shipments/{code}.pdf")
def shipment_pdf_export(
    code: str,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> Response:
    bundle = _bundle_or_404(session, code)
    rows = bundle.evidence()
    chains = verify_all(
        session, [spec.table for spec in CHAINS], prefix_lost=purged_tables(session)
    )
    manifest = manifest_for(bundle, rows, chain_results=chains, generated_by=user.email)
    body = shipment_pdf(bundle, manifest)
    _record(
        session,
        user,
        "export.shipment",
        bundle.code,
        {"format": "pdf", "rows": len(rows), "bundle_hash": manifest["bundle_hash"]},
    )
    return Response(
        content=body, media_type="application/pdf", headers=_attachment(f"{bundle.code}.pdf")
    )


@router.get("/exports/range.csv")
def range_csv_export(
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    corridor: str | None = None,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> Response:
    """Every reading in a window, one row each — the manager's whole-fleet extract."""
    if end < start:
        raise HTTPException(status_code=422, detail="`to` is before `from`")
    if (end - start).days > MAX_RANGE_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"the window is longer than {MAX_RANGE_DAYS} days; export it in parts",
        )
    body = range_csv(session, start, end, corridor=corridor)
    rows = max(len(body.splitlines()) - 1, 0)
    _record(
        session,
        user,
        "export.range",
        corridor or "fleet",
        {"format": "csv", "rows": rows, "from": start.isoformat(), "to": end.isoformat()},
    )
    return Response(
        content=body,
        media_type="text/csv",
        headers=_attachment(f"telemetry-{start:%Y%m%d}-{end:%Y%m%d}.csv"),
    )


@router.get("/audit/verify")
def audit_verify(
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> dict[str, Any]:
    """Recompute every chain and name the first row that does not link."""
    results = verify_all(session, prefix_lost=purged_tables(session))
    ok = overall_ok(results)
    _record(
        session,
        user,
        "audit.verify",
        "chains",
        {"ok": ok, "rows": {result.table: result.rows for result in results}},
    )
    return {
        "ok": ok,
        "checked_at": datetime.now(UTC).isoformat(),
        "chains": [result.as_dict() for result in results],
    }


@router.get("/audit/log")
def audit_log(
    limit: int = Query(default=100, ge=1, le=1000),
    action: str | None = None,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> dict[str, Any]:
    """The newest audit rows, so the record explains itself without a database console."""
    query = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        query = query.where(AuditLog.action == action)
    rows = list(session.execute(query).scalars())
    return {
        "count": len(rows),
        "entries": [
            {
                "id": row.id,
                "at": row.at,
                "actor": row.actor,
                "action": row.action,
                "target": row.target,
                "detail": row.detail,
                "row_hash": row.row_hash,
            }
            for row in rows
        ],
    }


@router.post("/admin/retention/purge", response_model=RetentionReport)
def retention_purge(
    body: PurgeRequest,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> RetentionReport:
    """Destroy evidence older than the retention window — archived first, refused inside it."""
    settings = request.app.state.settings
    root = Path(settings.archive_dir)
    root.mkdir(parents=True, exist_ok=True)
    try:
        report = purge(
            session,
            request.app.state.engine,
            before=body.before,
            reason=body.reason,
            actor=user.email,
            now=datetime.now(UTC),
            months=settings.retention_months,
            archive_root=root,
            dry_run=body.dry_run,
        )
    except RetentionRefused as error:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "retention_guard",
                "message": str(error),
                "earliest": error.earliest.isoformat(),
                "months": error.months,
            },
        ) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return RetentionReport(**report)
