"""A shipment record as one CSV a spreadsheet can open and a program can re-verify.

The first row is the manifest (kind, counts, chain verdict, fingerprint) so the file carries its
own provenance; every following row is one piece of evidence, its canonical payload as JSON in a
single cell, and the two hashes the database stored for it. Nothing human-readable is used to
recompute a hash — the `payload_json` cell is the exact bytes that were hashed.
"""

from __future__ import annotations

import json
from typing import Any

from ..audit.chain import canonical

MANIFEST = "manifest"
READING = "telemetry_readings"
ALERT = "alert_events"
POD = "pod_records"
AUDIT = "audit_log"

HEADER = (
    "record_type,row_id,summary,payload_json,prev_hash,row_hash"
)


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    if any(ch in text for ch in [",", '"', "\n", "\r"]):
        return '"' + text.replace('"', '""') + '"'
    return text


def csv_document(manifest: dict[str, Any], rows: list[Any]) -> str:
    lines = [HEADER]
    lines.append(
        ",".join(
            [
                MANIFEST,
                "",
                _cell(f"{manifest.get('shipment', '')} {manifest.get('vehicle', '')}".strip()),
                _cell(canonical(manifest)),
                "",
                "",
            ]
        )
    )
    for row in rows:
        lines.append(
            ",".join(
                [
                    row.table,
                    str(row.row_id),
                    _cell(row.summary),
                    _cell(canonical(row.payload)),
                    row.prev_hash,
                    row.row_hash,
                ]
            )
        )
    return "\n".join(lines) + "\n"


def parse_csv(text: str) -> dict[str, Any]:
    """Read a record back into the same document shape the JSON export has.

    Enough of CSV (quoted cells, doubled quotes) to round-trip this file, not a general parser
    for files this project did not write.
    """
    rows = _rows(text)
    if not rows or rows[0] != list(HEADER.split(",")):
        raise ValueError("this is not a shipment record: unexpected header")
    manifest: dict[str, Any] = {}
    evidence: list[dict[str, Any]] = []
    for row in rows[1:]:
        record_type, row_id, summary, payload_json, prev_hash, row_hash = row
        if record_type == MANIFEST:
            manifest = json.loads(payload_json)
            continue
        evidence.append(
            {
                "table": record_type,
                "row_id": int(row_id or 0),
                "summary": summary,
                "payload": json.loads(payload_json),
                "prev_hash": prev_hash,
                "row_hash": row_hash,
            }
        )
    return {"manifest": manifest, "evidence": evidence}


def _rows(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    row: list[str] = []
    cell: list[str] = []
    quoted = False
    index = 0
    while index < len(text):
        char = text[index]
        if quoted:
            if char == '"':
                if index + 1 < len(text) and text[index + 1] == '"':
                    cell.append('"')
                    index += 1
                else:
                    quoted = False
            else:
                cell.append(char)
        elif char == '"':
            quoted = True
        elif char == ",":
            row.append("".join(cell))
            cell = []
        elif char in "\r\n":
            if char == "\r" and index + 1 < len(text) and text[index + 1] == "\n":
                index += 1
            row.append("".join(cell))
            if row != [""]:
                rows.append(row)
            row, cell = [], []
        else:
            cell.append(char)
        index += 1
    if cell or row:
        row.append("".join(cell))
        if row != [""]:
            rows.append(row)
    return rows


__all__ = ["ALERT", "AUDIT", "HEADER", "MANIFEST", "POD", "READING", "csv_document", "parse_csv"]
