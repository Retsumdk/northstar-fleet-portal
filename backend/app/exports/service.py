"""Turn one shipment bundle into the three things a client files: a JSON record, a CSV, a PDF."""

from __future__ import annotations

import statistics
from typing import Any

from .bundle import ShipmentBundle, row_detail, shipment_csv
from .pdf import build_pdf

READING_ROWS_IN_PDF = 300
WATCH_F = 37.0


def shipment_json(bundle: ShipmentBundle, manifest: dict[str, Any]) -> dict[str, Any]:
    """The machine-readable record: manifest, evidence rows and the human columns beside them."""
    rows = []
    for row in bundle.evidence():
        at, detail = row_detail(row.table, row.payload)
        rows.append({**row.as_dict(), "at": at, "detail": detail})
    return {
        "manifest": manifest,
        "shipment": {
            "code": bundle.shipment.code,
            "route": bundle.shipment.route_name,
            "status": bundle.shipment.status,
            "vehicle": bundle.vehicle.vehicle_id,
            "vin": bundle.vehicle.vin,
            "driver": bundle.driver,
            "opened_at": bundle.opened_at.isoformat(),
            "closed_at": (
                bundle.shift.ended_at.isoformat() if bundle.shift.ended_at is not None else None
            ),
        },
        "stops": [
            {
                "id": stop.id,
                "seq": stop.seq,
                "name": stop.name,
                "arrived_at": stop.arrived_at.isoformat() if stop.arrived_at else None,
            }
            for stop in bundle.stops
        ],
        "evidence": rows,
    }


def _reading_summary(bundle: ShipmentBundle) -> list[str]:
    temps = [float(reading.temp_f) for reading in bundle.readings]
    if not temps:
        return ["No readings arrived while this shipment was open."]
    return [
        f"{len(temps)} readings, lowest {min(temps):.1f} F, highest {max(temps):.1f} F, "
        f"mean {statistics.fmean(temps):.1f} F",
        f"{sum(1 for value in temps if value > 38.0)} readings above 38.0 F, "
        f"{sum(1 for value in temps if value >= WATCH_F)} at or above {WATCH_F:.1f} F",
    ]


def _reading_rows(bundle: ShipmentBundle) -> list[str]:
    """Every reading that is evidence of a problem, then the ends of the day if it was quiet."""
    interesting = [r for r in bundle.readings if float(r.temp_f) >= WATCH_F]
    shown = interesting if interesting else bundle.readings
    if len(shown) > READING_ROWS_IN_PDF:
        shown = shown[:READING_ROWS_IN_PDF]
    rows = []
    for reading in shown:
        at = reading.device_ts.isoformat(timespec="seconds")
        rows.append(
            f"{at}  {float(reading.temp_f):6.1f} F  "
            f"setpoint {reading.setpoint_c if reading.setpoint_c is not None else '—'} C  "
            f"{reading.lat:.4f},{reading.lng:.4f}  {reading.event_id}"
        )
    if len(shown) < len(interesting):
        rows.append(
            f"… {len(interesting) - len(shown)} further readings at or above "
            f"{WATCH_F:.1f} F are in the CSV and JSON files beside this report."
        )
    if not interesting:
        rows.append("No reading reached the watch level; every reading in the window is listed.")
    return rows


def shipment_pdf(bundle: ShipmentBundle, manifest: dict[str, Any]) -> bytes:
    alerts = []
    for event in bundle.alerts:
        at = event.at.isoformat(timespec="seconds")
        note = f" — note: {event.note}" if event.note else ""
        alerts.append(f"{at}  {event.kind:<12} by {event.actor}{note}")
    pods = [
        f"stop {pod.stop_id}  {pod.recipient_name}  signed {pod.at.isoformat(timespec='seconds')}  "
        f"signature {pod.signature_hash}"
        for pod in bundle.pods
    ]
    stops = [
        f"{stop.seq}. {stop.name}  "
        + (
            f"arrived {stop.arrived_at.isoformat(timespec='seconds')}"
            if stop.arrived_at
            else "not arrived"
        )
        for stop in bundle.stops
    ]
    counts = manifest["counts"]
    sections: list[tuple[str, list[str]]] = [
        (
            "Shipment",
            [
                f"{bundle.shipment.code} — route {bundle.shipment.route_name or '—'} "
                f"({bundle.shipment.status})",
                f"Vehicle {bundle.vehicle.vehicle_id} (VIN {bundle.vehicle.vin}), "
                f"driver {bundle.driver or '—'}",
                f"Window {bundle.opened_at.isoformat(timespec='seconds')} to "
                f"{bundle.window_end.isoformat(timespec='seconds')}",
            ],
        ),
        ("Temperature", _reading_summary(bundle) + _reading_rows(bundle)),
        (
            "Alerts, acknowledgements and resolutions",
            alerts or ["No alert was raised in this window."],
        ),
        ("Stops", stops or ["No stops were recorded for this shipment."]),
        ("Proof of delivery", pods or ["No proof of delivery was recorded for this shipment."]),
        (
            "Record integrity",
            [
                f"{counts['evidence_rows']} chained rows exported "
                f"({counts['readings']} readings, {counts['alert_events']} alert events, "
                f"{counts['pods']} proofs of delivery, {counts['audit_rows']} audit rows).",
                "Chains verified at export: "
                + (
                    "all intact."
                    if manifest["chain_ok"]
                    else str(manifest["chain_first_bad"])
                ),
                f"Bundle fingerprint {manifest['bundle_hash']}",
                f"Generated {manifest['generated_at']} by {manifest['generated_by']}.",
            ],
        ),
    ]
    return build_pdf(
        "Cold-chain shipment record",
        [
            f"{bundle.shipment.code} · {bundle.vehicle.vehicle_id} · "
            f"{bundle.opened_at.strftime('%Y-%m-%d')}",
            "Prepared for FSMA record-keeping (24-month retention). "
            "Hashes are SHA-256 over canonical JSON of each row.",
        ],
        sections,
        footer=f"{bundle.shipment.code} · Northstar Logistics Group",
    )


__all__ = ["shipment_csv", "shipment_json", "shipment_pdf"]
