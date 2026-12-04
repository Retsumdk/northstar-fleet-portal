"""Vehicle master CSV import.

Columns taken from the client's sheet: Vehicle ID, VIN, Samsara Device ID, Assigned Driver,
Driver Phone, Primary Corridor, Target Temp (°F). The live columns (Current Temp, Temp Delta,
Compliance Status) are formulas over telemetry and are never written to the master; the
observed temperature is read only to check the hand-made Corridor_Summary against the rows.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AuditLog, Vehicle, utcnow

REQUIRED_COLUMNS = (
    "Vehicle ID",
    "VIN",
    "Samsara Device ID",
    "Primary Corridor",
    "Target Temp (°F)",
)
OPTIONAL_COLUMNS = ("Assigned Driver", "Driver Phone", "Current Temp (°F)")
LIVE_ONLY_COLUMNS = ("Temp Delta (°F)", "Compliance Status")


class RejectedLine(TypedDict):
    row: int
    reason: str


class ImportOutcome(TypedDict):
    added: int
    updated: int
    unchanged: int
    rejected: list[RejectedLine]
    warnings: list[str]
    dry_run: bool


@dataclass
class ParsedRow:
    row_number: int
    vehicle_id: str
    vin: str
    samsara_device_id: str
    corridor: str
    target_temp_f: float
    driver_name: str | None
    driver_phone: str | None
    observed_temp_f: float | None


@dataclass
class ParsedImport:
    rows: list[ParsedRow] = field(default_factory=list)
    rejected: list[RejectedLine] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _clean(value: str | None) -> str:
    return (value or "").strip()


def parse_vehicle_csv(text: str) -> ParsedImport:
    result = ParsedImport()
    reader = csv.DictReader(io.StringIO(text))
    headers = [(_clean(h) or "") for h in (reader.fieldnames or [])]
    missing = [column for column in REQUIRED_COLUMNS if column not in headers]
    if missing:
        result.warnings.append("missing required column(s): " + ", ".join(missing))
        return result
    if any(column in headers for column in LIVE_ONLY_COLUMNS):
        result.warnings.append(
            "live columns (Temp Delta, Compliance Status) were ignored: they are formulas, "
            "not master data"
        )

    seen_vehicle_ids: set[str] = set()
    seen_vins: set[str] = set()
    seen_devices: set[str] = set()
    for index, raw in enumerate(reader, start=2):
        vehicle_id = _clean(raw.get("Vehicle ID"))
        vin = _clean(raw.get("VIN"))
        device = _clean(raw.get("Samsara Device ID"))
        corridor = _clean(raw.get("Primary Corridor"))
        target_raw = _clean(raw.get("Target Temp (°F)"))
        reasons: list[str] = []
        if not vehicle_id:
            reasons.append("Vehicle ID is empty")
        if not vin:
            reasons.append("VIN is empty")
        if not device:
            reasons.append("Samsara Device ID is empty")
        if not corridor:
            reasons.append("Primary Corridor is empty")
        try:
            target = float(target_raw)
        except ValueError:
            reasons.append(f"Target Temp (°F) is not a number: {target_raw!r}")
            target = 0.0
        if not (-20 <= target <= 60):
            reasons.append(f"Target Temp (°F) {target} is outside a reefer's plausible range")
        if vehicle_id and vehicle_id in seen_vehicle_ids:
            reasons.append(f"Vehicle ID {vehicle_id} appears twice in this file")
        if vin and vin in seen_vins:
            reasons.append(f"VIN {vin} appears twice in this file")
        if device and device in seen_devices:
            reasons.append(f"Samsara Device ID {device} appears twice in this file")
        observed_raw = _clean(raw.get("Current Temp (°F)"))
        observed: float | None = None
        if observed_raw:
            try:
                observed = float(observed_raw)
            except ValueError:
                result.warnings.append(
                    f"row {index}: Current Temp (°F) {observed_raw!r} is not a number and was "
                    "ignored for the corridor check"
                )
        if reasons:
            result.rejected.append({"row": index, "reason": "; ".join(reasons)})
            continue
        seen_vehicle_ids.add(vehicle_id)
        seen_vins.add(vin)
        seen_devices.add(device)
        result.rows.append(
            ParsedRow(
                row_number=index,
                vehicle_id=vehicle_id,
                vin=vin,
                samsara_device_id=device,
                corridor=corridor,
                target_temp_f=target,
                driver_name=_clean(raw.get("Assigned Driver")) or None,
                driver_phone=_clean(raw.get("Driver Phone")) or None,
                observed_temp_f=observed,
            )
        )
    return result


def parse_corridor_summary(text: str) -> tuple[dict[str, dict[str, float]], list[str]]:
    """Return {corridor: {vans, alerts, avg_temp}} and the warnings raised reading it."""
    summary: dict[str, dict[str, float]] = {}
    warnings: list[str] = []
    reader = csv.DictReader(io.StringIO(text))
    for raw in reader:
        corridor = _clean(raw.get("Corridor"))
        if not corridor:
            continue
        entry: dict[str, float] = {}
        for key, column in (
            ("vans", "Active Vans"),
            ("alerts", "Active Alerts"),
            ("avg_temp", "Avg Cargo Temp (°F)"),
        ):
            value = _clean(raw.get(column))
            try:
                entry[key] = float(value) if value else 0.0
            except ValueError:
                warnings.append(f"corridor summary: {column} {value!r} is not a number")
                entry[key] = 0.0
        summary[corridor] = entry
    return summary, warnings


def compare_summary(
    rows: list[ParsedRow],
    summary: dict[str, dict[str, float]],
    threshold_f: float,
) -> list[str]:
    """Report where the hand-made summary disagrees with the rows; trust neither silently."""
    warnings: list[str] = []
    declared_total = int(sum(item["vans"] for item in summary.values()))
    if declared_total and declared_total != len(rows):
        warnings.append(
            f"corridor summary declares {declared_total} active vans but the master has "
            f"{len(rows)} rows; corridors were recomputed from the rows"
        )
    rows_by_corridor: dict[str, list[ParsedRow]] = {}
    for row in rows:
        rows_by_corridor.setdefault(row.corridor, []).append(row)
    for corridor, item in summary.items():
        if corridor not in rows_by_corridor:
            warnings.append(
                f"corridor summary names {corridor} with {int(item['vans'])} vans but no "
                "master row carries that corridor"
            )
            continue
        if item["alerts"] > 0:
            hot = [
                row.vehicle_id
                for row in rows_by_corridor[corridor]
                if row.observed_temp_f is not None and row.observed_temp_f > threshold_f
            ]
            if not hot:
                warnings.append(
                    f"corridor summary reports {int(item['alerts'])} active alert(s) in "
                    f"{corridor}, but no master row in that corridor reads above "
                    f"{threshold_f} °F"
                )
    for corridor in rows_by_corridor:
        if summary and corridor not in summary:
            warnings.append(f"master row corridor {corridor} is absent from the corridor summary")
    return warnings


def apply_import(
    session: Session,
    parsed: ParsedImport,
    summary: dict[str, dict[str, float]] | None,
    threshold_f: float,
    actor: str,
    dry_run: bool,
) -> ImportOutcome:
    warnings = list(parsed.warnings)
    if summary:
        warnings.extend(compare_summary(parsed.rows, summary, threshold_f))
    else:
        warnings.append(
            "no corridor summary was supplied; the import cannot be checked against the "
            "hand-made totals"
        )

    added = updated = unchanged = 0
    for row in parsed.rows:
        existing = session.execute(
            select(Vehicle).where(Vehicle.vehicle_id == row.vehicle_id)
        ).scalar_one_or_none()
        if existing is None:
            added += 1
            if not dry_run:
                session.add(
                    Vehicle(
                        vehicle_id=row.vehicle_id,
                        vin=row.vin,
                        samsara_device_id=row.samsara_device_id,
                        corridor=row.corridor,
                        target_temp_f=row.target_temp_f,
                        assigned_driver_name=row.driver_name,
                        driver_phone=row.driver_phone,
                    )
                )
            continue
        changed = (
            existing.vin != row.vin
            or existing.samsara_device_id != row.samsara_device_id
            or existing.corridor != row.corridor
            or existing.target_temp_f != row.target_temp_f
            or existing.assigned_driver_name != row.driver_name
            or existing.driver_phone != row.driver_phone
        )
        if not changed:
            unchanged += 1
            continue
        updated += 1
        if not dry_run:
            existing.vin = row.vin
            existing.samsara_device_id = row.samsara_device_id
            existing.corridor = row.corridor
            existing.target_temp_f = row.target_temp_f
            existing.assigned_driver_name = row.driver_name
            existing.driver_phone = row.driver_phone

    if not dry_run:
        from ..audit.chain import chain_hash, head_hash

        detail = {
            "added": added,
            "updated": updated,
            "unchanged": unchanged,
            "rejected": len(parsed.rejected),
        }
        at = utcnow()
        payload = {
            "at": at,
            "actor": actor,
            "action": "vehicles.import",
            "target": "vehicles",
            "detail": detail,
        }
        prev = head_hash(session, AuditLog)
        session.add(
            AuditLog(
                at=at,
                actor=actor,
                action="vehicles.import",
                target="vehicles",
                detail=json.dumps(detail, sort_keys=True),
                prev_hash=prev,
                row_hash=chain_hash(payload, prev),
            )
        )
        session.commit()

    return {
        "added": added,
        "updated": updated,
        "unchanged": unchanged,
        "rejected": parsed.rejected,
        "warnings": warnings,
        "dry_run": dry_run,
    }
