"""Administrative routes: the vehicle master import and a read-back of what it wrote.

Guarded by the bootstrap token until RBAC lands in milestone 3.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..imports.vehicles import apply_import, parse_corridor_summary, parse_vehicle_csv
from ..models import Vehicle
from ..schemas import ImportReport, RejectedRow
from .deps import get_session, require_admin_token

router = APIRouter()

MAX_CSV_BYTES = 2 * 1024 * 1024


def _read_csv(upload: UploadFile, label: str) -> str:
    raw = upload.file.read()
    if len(raw) > MAX_CSV_BYTES:
        raise HTTPException(status_code=413, detail=f"{label} is larger than 2 MB")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"{label} is not UTF-8: {exc}") from exc


@router.post("/admin/vehicles/import", response_model=ImportReport)
def import_vehicles(
    request: Request,
    file: UploadFile = File(..., description="vehicle master CSV"),
    corridor_summary: UploadFile | None = File(default=None),
    dry_run: bool = False,
    session: Session = Depends(get_session),
    actor: str = Depends(require_admin_token),
) -> ImportReport:
    text = _read_csv(file, "vehicle master")
    parsed = parse_vehicle_csv(text)
    if not parsed.rows and parsed.rejected and not parsed.warnings:
        raise HTTPException(status_code=422, detail="no usable rows in the vehicle master")
    summary = None
    if corridor_summary is not None:
        summary, summary_warnings = parse_corridor_summary(
            _read_csv(corridor_summary, "corridor summary")
        )
        parsed.warnings.extend(summary_warnings)
    report = apply_import(
        session,
        parsed,
        summary,
        threshold_f=request.app.state.settings.alert_threshold_f,
        actor=actor,
        dry_run=dry_run,
    )
    return ImportReport(
        added=int(report["added"]),
        updated=int(report["updated"]),
        unchanged=int(report["unchanged"]),
        rejected=[RejectedRow(**row) for row in report["rejected"]],
        warnings=list(report["warnings"]),
        dry_run=bool(report["dry_run"]),
    )


@router.get("/admin/vehicles")
def list_vehicles(
    session: Session = Depends(get_session),
    _: str = Depends(require_admin_token),
) -> dict[str, object]:
    rows = session.execute(select(Vehicle).order_by(Vehicle.vehicle_id)).scalars().all()
    return {
        "count": len(rows),
        "vehicles": [
            {
                "vehicle_id": row.vehicle_id,
                "vin": row.vin,
                "samsara_device_id": row.samsara_device_id,
                "corridor": row.corridor,
                "target_temp_f": row.target_temp_f,
                "assigned_driver_name": row.assigned_driver_name,
            }
            for row in rows
        ],
    }
