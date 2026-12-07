"""A printable shipment record, written as PDF directly.

The project ships no PDF dependency, and one page of text does not need one: this module emits
the PDF objects (catalog, pages, two Type 1 fonts, one content stream per page) and a correct
cross-reference table. Text is left uncompressed on purpose — a record whose owner can open it
in a text editor and read the numbers is a small honesty gain for a few kilobytes.

Layout is deliberately plain: a title, the manifest facts, each piece of evidence on one wrapped
line with its row hash. Colour is never used to carry meaning, because the same information is
also printed on the CSV and JSON exports.
"""

from __future__ import annotations

from typing import Any

PAGE_WIDTH = 612.0
PAGE_HEIGHT = 792.0
MARGIN = 54.0
LINE_HEIGHT = 12.0
BODY_SIZE = 9.0
SMALL_SIZE = 8.0
TITLE_SIZE = 15.0

MAX_CHARS = 96


def _escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\r", " ")
        .replace("\t", " ")
    )


def _wrap(text: str, width: int = MAX_CHARS) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            while len(word) > width:
                lines.append(word[:width])
                word = word[width:]
            current = word
    if current:
        lines.append(current)
    return lines or [""]


class _Page:
    def __init__(self) -> None:
        self.ops: list[str] = []

    def text(self, x: float, y: float, size: float, font: str, value: str) -> None:
        self.ops.append(
            f"BT /{font} {size:.1f} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm ({_escape(value)}) Tj ET"
        )


def _pages(lines: list[tuple[str, str, float]]) -> list[_Page]:
    """Lay out (kind, text, size) tuples; kind is 'title' | 'head' | 'body' | 'rule'."""
    pages: list[_Page] = []
    page = _Page()
    y = PAGE_HEIGHT - MARGIN
    pages.append(page)
    for kind, text, size in lines:
        if kind == "rule":
            y -= LINE_HEIGHT / 2
            page.ops.append(
                f"0.6 w 0.55 0.55 0.55 RG {MARGIN:.2f} {y:.2f} m "
                f"{PAGE_WIDTH - MARGIN:.2f} {y:.2f} l S"
            )
            y -= LINE_HEIGHT / 2
            continue
        if kind == "gap":
            y -= LINE_HEIGHT / 2
            continue
        font = "F2" if kind in {"title", "head"} else "F1"
        for line in _wrap(text):
            if y < MARGIN + LINE_HEIGHT:
                page = _Page()
                pages.append(page)
                y = PAGE_HEIGHT - MARGIN
            y -= LINE_HEIGHT if kind != "title" else LINE_HEIGHT + 4
            page.text(MARGIN, y, size, font, line)
    return pages


def _stream(page: _Page) -> bytes:
    return ("\n".join(page.ops) + "\n").encode("latin-1", errors="replace")


def render_shipment(manifest: dict[str, Any], rows: list[Any]) -> bytes:
    """The printable record for one shipment."""
    header = manifest.get("shipment") or ""
    vehicle = manifest.get("vehicle") or ""
    window = manifest.get("window") or {}
    counts = manifest.get("counts") or {}
    lines: list[tuple[str, str, float]] = [
        ("title", f"Shipment record {header}", TITLE_SIZE),
        ("body", f"Vehicle {vehicle} · driver {manifest.get('driver') or 'unassigned'}", BODY_SIZE),
        (
            "body",
            f"Window {window.get('from', '')} to {window.get('to', '')}",
            BODY_SIZE,
        ),
        (
            "body",
            "Produced "
            f"{manifest.get('generated_at', '')} by {manifest.get('generated_by', '')}",
            SMALL_SIZE,
        ),
        ("gap", "", BODY_SIZE),
        (
            "body",
            "Cold-chain record: "
            f"{counts.get('readings', 0)} temperature readings, "
            f"{counts.get('alert_events', 0)} alert events, "
            f"{counts.get('pods', 0)} signed deliveries, "
            f"{counts.get('stops', 0)} stops.",
            BODY_SIZE,
        ),
        (
            "body",
            "Hash chain at export: "
            + (
                "intact"
                if manifest.get("chain_ok")
                else f"BROKEN — {manifest.get('chain_first_bad')}"
            ),
            BODY_SIZE,
        ),
        (
            "body",
            f"Record fingerprint (SHA-256): {manifest.get('bundle_hash', '')}",
            SMALL_SIZE,
        ),
        ("rule", "", BODY_SIZE),
    ]
    by_table: dict[str, list[Any]] = {}
    for row in rows:
        by_table.setdefault(str(getattr(row, "table", "")), []).append(row)
    titles = {
        "telemetry_readings": "Temperature readings",
        "alert_events": "Alerts, acknowledgements and notes",
        "pod_records": "Proof of delivery",
        "audit_log": "Audit trail",
    }
    for table in [
        "telemetry_readings",
        "alert_events",
        "pod_records",
        "audit_log",
    ]:
        entries = by_table.get(table) or []
        if not entries:
            continue
        lines.append(("head", f"{titles[table]} ({len(entries)})", BODY_SIZE + 1))
        for row in entries:
            summary = str(getattr(row, "summary", "")).strip()
            row_hash = str(getattr(row, "row_hash", ""))
            lines.append(
                (
                    "body",
                    f"{summary}   [{row_hash[:16]}…]",
                    SMALL_SIZE,
                )
            )
        lines.append(("gap", "", BODY_SIZE))
    lines.append(
        (
            "body",
            "Every line above is one row of the append-only record. The two hashes stored with "
            "each row, plus the fingerprint above, let this file be checked against the database "
            "without trusting the file.",
            SMALL_SIZE,
        )
    )
    lines.append(
        (
            "body",
            "Retention: cold-chain records are kept for at least 24 months and may not be purged "
            "inside that period.",
            SMALL_SIZE,
        )
    )
    return _serialise(_pages(lines), str(header))


def _serialise(pages: list[_Page], title: str) -> bytes:
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add(
        b"<< /Type /Catalog /Pages 0 0 R "
        b"/ViewerPreferences << /DisplayDocTitle true >> >>"
    )
    pages_id = add(b"<< /Type /Pages /Kids [] /Count 0 >>")
    regular_id = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    bold_id = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
        b"/Encoding /WinAnsiEncoding >>"
    )
    info_id = add(
        (
            "<< /Title ("
            + _escape(title)
            + ") /Producer (Northstar Fleet Portal) /Creator (Northstar Fleet Portal) >>"
        ).encode("latin-1", errors="replace")
    )

    kids: list[int] = []
    for page in pages:
        content = _stream(page)
        content_id = add(
            b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream"
        )
        page_id = add(
            (
                f"<< /Type /Page /Parent {pages_id} 0 R "
                f"/MediaBox [0 0 {PAGE_WIDTH:.0f} {PAGE_HEIGHT:.0f}] "
                f"/Resources << /Font << /F1 {regular_id} 0 R /F2 {bold_id} 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode()
        )
        kids.append(page_id)

    objects[catalog_id - 1] = (
        f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()
    )
    objects[pages_id - 1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{kid} 0 R' for kid in kids)}] /Count {len(kids)} >>"
    ).encode()

    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(output)
    output += f"xref\n0 {len(objects) + 1}\n".encode()
    output += b"0000000000 65535 f \n"
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode()
    output += (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R /Info {info_id} 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(output)


def build_pdf(
    title: str,
    preamble: list[str],
    sections: list[tuple[str, list[str]]],
    *,
    footer: str = "",
) -> bytes:
    """A document from a title, a few lines of preamble, headed sections and a page footer."""
    lines: list[tuple[str, str, float]] = [("title", title, TITLE_SIZE)]
    for line in preamble:
        lines.append(("body", line, SMALL_SIZE))
    lines.append(("rule", "", BODY_SIZE))
    for heading, body in sections:
        lines.append(("head", heading, BODY_SIZE + 1))
        for entry in body or ["—"]:
            lines.append(("body", entry, BODY_SIZE))
        lines.append(("gap", "", BODY_SIZE))
    pages = _pages(lines)
    if footer:
        for number, page in enumerate(pages, start=1):
            page.text(MARGIN, MARGIN / 2, SMALL_SIZE, "F1", f"{footer} {number}/{len(pages)}")
    return _serialise(pages, title)


__all__ = ["build_pdf", "render_shipment"]
