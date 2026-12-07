"""The shipment record as a printable page: what an auditor reads, with the fingerprints kept.

Every number here comes from the same bundle the CSV and the JSON carry. Long reading lists are
abbreviated in the document (the CSV has every row) and the document says so, so nobody has to
guess whether a page is the whole record.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..engine.thresholds import aware
from .bundle import ShipmentBundle
from .pdf import build_pdf

READING_LINES = 600


def _stamp(value: datetime | None) -> str:
    if value is None:
        return "—"
    return aware(value).strftime("%Y-%m-%d %H:%M:%S UTC")


def shipment_report(bundle: ShipmentBundle, manifest: dict[str, Any]) -> bytes:
    shipment = bundle.shipment
    vehicle = bundle.vehicle
    shift = bundle.shift
    sections: list[tuple[str, list[str]]] = []

    sections.append(
        (
            "Shipment",
            [
                f"Shipment code: {shipment.code}",
                f"Status: {shipment.status}"
                + (f" (closed {_stamp(shipment.closed_at)})" if shipment.closed_at else ""),
                f"Vehicle: {vehicle.vehicle_id} · VIN {vehicle.vin} · "
                f"corridor {vehicle.corridor or '—'}",
                f"Driver: {bundle.driver or '—'} · shift opened {_stamp(shift.started_at)}"
                + (f" · closed {_stamp(shift.ended_at)}" if shift.ended_at else ""),
                f"Record window: {_stamp(bundle.opened_at)} to {_stamp(bundle.window_end)}",
                f"Generated: {manifest['generated_at']} by {manifest['generated_by']}",
            ],
        )
    )
    sections.append(
        (
            "Pre-trip check",
            [
                f"Reefer temperature at departure: {float(shift.pretrip_temp_f):.1f} F",
                f"Pre-trip photo sha256: {shift.pretrip_photo_hash or '—'}",
            ],
        )
    )

    pods_by_stop = {pod.stop_id: pod for pod in bundle.pods}
    stop_lines: list[str] = []
    for stop in bundle.stops:
        pod = pods_by_stop.get(stop.id)
        arrived = _stamp(stop.arrived_at) if stop.arrived_at else "not stamped"
        if pod is None:
            stop_lines.append(f"{stop.seq}. {stop.name} — arrived {arrived} — no proof of delivery")
        else:
            stop_lines.append(
                f"{stop.seq}. {stop.name} — arrived {arrived} — signed by {pod.recipient_name} "
                f"at {_stamp(pod.at)} (signature {pod.signature_hash[:32]}…)"
            )
    sections.append(("Stops and proof of delivery", stop_lines or ["No stops were recorded."]))

    reading_lines = [
        f"{_stamp(reading.device_ts)} — {float(reading.temp_f):.1f} F "
        f"(setpoint {reading.setpoint_c if reading.setpoint_c is not None else '—'} C) "
        f"at {reading.lat},{reading.lng}"
        for reading in bundle.readings[:READING_LINES]
    ]
    if not reading_lines:
        reading_lines = ["No temperature readings fall inside this shipment's window."]
    elif len(bundle.readings) > READING_LINES:
        reading_lines.append(
            f"… {len(bundle.readings) - READING_LINES} further readings are in the CSV export."
        )
    sections.append(("Temperature readings", reading_lines))

    alert_lines: list[str] = []
    for event in bundle.alerts:
        note = f" — note: {event.note}" if event.note else ""
        alert_lines.append(f"{_stamp(event.at)} — {event.kind} by {event.actor}{note}")
    sections.append(
        (
            "Alerts and acknowledgements",
            alert_lines or ["No alerts were raised during this shipment."],
        )
    )

    counts = manifest["counts"]
    sections.append(
        (
            "Chain and fingerprint",
            [
                f"Chained rows exported: {counts['evidence_rows']} "
                f"({counts['readings']} readings, {counts['alert_events']} alert events, "
                f"{counts['pods']} proofs of delivery, {counts['audit_rows']} audit rows).",
                "Hash chain at export: "
                + (
                    "intact"
                    if manifest["chain_ok"]
                    else f"BROKEN at {manifest['chain_first_bad']}"
                ),
                f"File fingerprint (sha256 over the exported rows): {manifest['bundle_hash']}",
                "Each row is chained to the row before it in its table; the CSV carries every "
                "row's stored hash, previous hash and canonical payload so the chain can be "
                "recomputed without this server.",
            ],
        )
    )

    return build_pdf(
        "Northstar Logistics — cold-chain shipment record",
        [
            f"{shipment.code} · {vehicle.vehicle_id} · {bundle.driver or 'unassigned driver'}",
            "Prepared from the append-only telemetry, alert and proof-of-delivery record.",
        ],
        sections,
        footer="Northstar Logistics Group · FSMA record · page",
    )


__all__ = ["shipment_report"]
