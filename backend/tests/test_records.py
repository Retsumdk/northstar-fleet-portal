"""REQ-05: the record explains itself, can be re-verified away from this server, and is kept.

Milestone 5's definition of done in DESIGN §6: tamper a row in a scratch database and `verify`
names the first bad row; a shipment export carries its readings, its alert, the dispatcher's
acknowledgement note and the proof of delivery, and re-verifies on its own; a purge is refused
inside the 24-month window. Nothing here mocks the database: the flow runs against real SQLite
files, real hash chains and the real append-only triggers.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from backend.app.db import install_append_only_triggers
from backend.app.exports.bundle import verify_document
from backend.app.exports.csv import parse_csv
from backend.app.models import Shift, Shipment, TelemetryReading, Vehicle

from .conftest import import_master, login
from .test_alerts_api import drive
from .test_driver import PNG, b64

Headers = dict[str, dict[str, str]]


@pytest.fixture()
def vehicles(client: TestClient, manager: dict[str, str], users) -> None:
    """The fixture master imported, with VAN-087 assigned to the seeded driver."""
    assert import_master(client, manager).status_code == 200
    with client.app.state.session_factory() as session:
        van87 = session.execute(
            select(Vehicle).where(Vehicle.vehicle_id == "VAN-087")
        ).scalar_one()
        van87.assigned_driver_id = users["driver"].id
        session.commit()


def _backdate_shift(app, minutes: int) -> None:
    """Start the record before the readings arrive: a shift window has to contain its evidence."""
    opened = datetime.now(UTC) - timedelta(minutes=minutes)
    with app.state.session_factory() as session:
        shift = session.execute(select(Shift).order_by(Shift.id.desc()).limit(1)).scalar_one()
        shift.started_at = opened
        shipment = session.execute(
            select(Shipment).where(Shipment.shift_id == shift.id)
        ).scalar_one()
        shipment.created_at = opened
        session.commit()


def _open_shipment(client: TestClient, headers: Headers) -> dict[str, object]:
    response = client.post(
        "/api/v1/driver/shifts/start",
        json={
            "vehicle_id": "VAN-087",
            "pretrip_temp_f": 34.5,
            "photo_base64": b64(PNG),
            "photo_mime": "image/png",
            "route_name": "MD-Baltimore AM",
            "stops": [
                {"name": "Harbor Market", "lat": 39.28, "lng": -76.61},
                {"name": "Fells Point Grocer", "lat": 39.29, "lng": -76.59},
            ],
        },
        headers=headers["driver"],
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _raise_an_alert(client: TestClient) -> str:
    first = datetime.now(UTC) - timedelta(minutes=30)
    drive(client, celsius=5.0, first=first, seconds=600)
    response = client.get("/api/v1/alerts", headers=login(client, "manager"))
    assert response.status_code == 200, response.text
    alerts = response.json()["alerts"]
    assert len(alerts) == 1, alerts
    return str(alerts[0]["alert_key"])


def _record_a_delivery(client: TestClient, headers: Headers, shift: dict[str, object]) -> None:
    stops = shift["stops"]
    assert isinstance(stops, list)
    stop_id = int(stops[0]["id"])
    assert (
        client.post(f"/api/v1/driver/stops/{stop_id}/arrive", headers=headers["driver"]).status_code
        == 200
    )
    pod = client.post(
        f"/api/v1/driver/stops/{stop_id}/pod",
        json={
            "recipient_name": "L. Moreno",
            "signature_base64": base64.b64encode(PNG).decode("ascii"),
            "signature_mime": "image/png",
            "lat": 39.28,
            "lng": -76.61,
        },
        headers=headers["driver"],
    )
    assert pod.status_code == 200, pod.text


@pytest.fixture()
def recorded_shipment(
    client: TestClient, app, headers: Headers, vehicles: None
) -> str:
    """A closed VAN-087 shipment with readings, one acknowledged alert and a signed stop."""
    shift = _open_shipment(client, headers)
    _backdate_shift(app, 45)
    alert_key = _raise_an_alert(client)
    ack = client.post(
        f"/api/v1/alerts/{alert_key}/acknowledge",
        json={"note": "Called the driver; reefer reset at the Baltimore yard."},
        headers=headers["dispatcher"],
    )
    assert ack.status_code == 200, ack.text
    _record_a_delivery(client, headers, shift)
    end = client.post("/api/v1/driver/shifts/end", headers=headers["driver"])
    assert end.status_code == 200, end.text
    code = str(shift["shipment"]["code"])  # type: ignore[index]
    return code


def test_a_shipment_export_carries_its_record_and_re_verifies(
    client: TestClient, recorded_shipment: str
) -> None:
    response = client.get(
        f"/api/v1/exports/shipments/{recorded_shipment}.csv", headers=login(client, "manager")
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    document = parse_csv(response.text)
    ok, why = verify_document(document)
    assert ok, why

    manifest = document["manifest"]
    assert manifest["shipment"] == recorded_shipment
    assert manifest["vehicle"] == "VAN-087"
    assert manifest["chain_ok"] is True
    assert manifest["counts"]["readings"] >= 21
    assert manifest["counts"]["alert_events"] >= 2
    assert manifest["counts"]["pods"] == 1
    assert manifest["counts"]["stops"] == 2

    tables = [row["table"] for row in document["evidence"]]
    assert "telemetry_readings" in tables
    assert "alert_events" in tables
    assert "pod_records" in tables
    notes = [row["payload"].get("note") for row in document["evidence"]]
    assert "Called the driver; reefer reset at the Baltimore yard." in notes


def test_the_same_record_as_json_verifies_and_names_the_acknowledgement(
    client: TestClient, recorded_shipment: str
) -> None:
    response = client.get(
        f"/api/v1/exports/shipments/{recorded_shipment}.json", headers=login(client, "manager")
    )
    assert response.status_code == 200, response.text
    document = json.loads(response.text)
    ok, why = verify_document(document)
    assert ok, why
    assert document["manifest"]["chain_ok"] is True
    assert document["shipment"]["status"] == "closed"
    assert any(
        (row["detail"].get("note") or "").startswith("Called the driver")
        for row in document["evidence"]
        if row["table"] == "alert_events"
    )


def test_the_pdf_is_a_document_a_person_can_open(
    client: TestClient, recorded_shipment: str
) -> None:
    response = client.get(
        f"/api/v1/exports/shipments/{recorded_shipment}.pdf", headers=login(client, "manager")
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    body = response.content
    assert body.startswith(b"%PDF-1.4")
    assert body.rstrip().endswith(b"%%EOF")
    assert recorded_shipment.encode() in body
    assert b"Proof of delivery" in body
    assert b"L. Moreno" in body


def test_an_untouched_record_verifies_on_every_chain(
    client: TestClient, recorded_shipment: str
) -> None:
    response = client.get("/api/v1/audit/verify", headers=login(client, "manager"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True, body
    checked = {chain["table"]: chain for chain in body["chains"]}
    assert set(checked) == {
        "telemetry_readings",
        "alert_events",
        "pod_records",
        "quarantine_events",
        "audit_log",
    }
    assert checked["telemetry_readings"]["rows"] >= 21
    assert checked["pod_records"]["rows"] == 1


def test_a_changed_reading_is_named_by_the_verify_endpoint(
    client: TestClient, app, recorded_shipment: str
) -> None:
    """Tamper in a scratch copy of the record: the chain has to notice and point at the row."""
    engine = app.state.engine
    with app.state.session_factory() as session:
        row_id = session.execute(
            select(TelemetryReading.id).order_by(TelemetryReading.id).limit(1)
        ).scalar_one()
    with engine.begin() as conn:
        conn.execute(text("DROP TRIGGER telemetry_readings_no_update"))
        conn.execute(
            text("UPDATE telemetry_readings SET temp_f = 33.3 WHERE id = :row"), {"row": row_id}
        )

    body = client.get("/api/v1/audit/verify", headers=login(client, "manager")).json()
    assert body["ok"] is False
    chain = next(chain for chain in body["chains"] if chain["table"] == "telemetry_readings")
    assert chain["ok"] is False
    assert chain["first_bad_row"] == row_id
    assert "changed after it was written" in chain["reason"]


def test_a_second_change_does_not_hide_behind_the_first(
    client: TestClient, app, recorded_shipment: str
) -> None:
    """The endpoint reports the *oldest* break, so a later edit cannot mask an earlier one."""
    engine = app.state.engine
    with app.state.session_factory() as session:
        ids = list(
            session.execute(
                select(TelemetryReading.id).order_by(TelemetryReading.id).limit(3)
            ).scalars()
        )
    with engine.begin() as conn:
        conn.execute(text("DROP TRIGGER telemetry_readings_no_update"))
        for row_id in ids:
            conn.execute(
                text("UPDATE telemetry_readings SET lat = lat + 0.5 WHERE id = :row"),
                {"row": row_id},
            )
    body = client.get("/api/v1/audit/verify", headers=login(client, "manager")).json()
    chain = next(chain for chain in body["chains"] if chain["table"] == "telemetry_readings")
    assert chain["first_bad_row"] == ids[0]


def test_a_purge_inside_the_retention_window_is_refused(
    client: TestClient, recorded_shipment: str
) -> None:
    before = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    response = client.post(
        "/api/v1/admin/retention/purge",
        json={"before": before, "reason": "quarterly clean-up of old telemetry"},
        headers=login(client, "manager"),
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["error"] == "retention_guard"
    assert "retention is 24 months" in detail["message"]
    assert "earliest" in detail
    # Nothing was removed: the record still verifies.
    assert client.get("/api/v1/audit/verify", headers=login(client, "manager")).json()["ok"] is True


def test_a_purge_before_the_window_archives_before_it_removes(
    client: TestClient, app, recorded_shipment: str, tmp_path: Path
) -> None:
    engine = app.state.engine
    old = datetime.now(UTC) - timedelta(days=800)
    with app.state.session_factory() as session:
        row_id = session.execute(
            select(TelemetryReading.id).order_by(TelemetryReading.id).limit(1)
        ).scalar_one()
    # An old row is made by hand in this scratch database, with the guard lifted for one
    # statement: a purge is the only code path allowed to remove evidence, never a test.
    with engine.begin() as conn:
        conn.execute(text("DROP TRIGGER telemetry_readings_no_update"))
        conn.execute(
            text("UPDATE telemetry_readings SET device_ts = :when WHERE id = :row"),
            {"when": old.replace(tzinfo=None), "row": row_id},
        )
    install_append_only_triggers(engine)

    before = (datetime.now(UTC) - timedelta(days=790)).isoformat()
    response = client.post(
        "/api/v1/admin/retention/purge",
        json={"before": before, "reason": "twenty-six months of telemetry expired"},
        headers=login(client, "manager"),
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["dry_run"] is False
    assert report["counts"]["telemetry_readings"] == 1
    archive = Path(report["archive"])
    assert (archive / "manifest.json").is_file()
    lines = (archive / "telemetry_readings.jsonl").read_text().strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["row_id"] == row_id

    with engine.begin() as conn:
        remaining = conn.execute(
            text("SELECT COUNT(*) FROM telemetry_readings WHERE id = :row"), {"row": row_id}
        ).scalar_one()
    assert remaining == 0

    body = client.get("/api/v1/audit/verify", headers=login(client, "manager")).json()
    chain = next(chain for chain in body["chains"] if chain["table"] == "telemetry_readings")
    assert chain["ok"] is True
    assert chain["prefix_archived"] is True


def test_the_range_export_covers_the_window(
    client: TestClient, recorded_shipment: str
) -> None:
    start = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    end = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    response = client.get(
        "/api/v1/exports/range.csv",
        params={"from": start, "to": end},
        headers=login(client, "manager"),
    )
    assert response.status_code == 200, response.text
    lines = response.text.strip().splitlines()
    assert lines[0].startswith("received_at,device_ts,vehicle_id")
    assert len(lines) - 1 >= 21
    assert "VAN-087" in response.text

    backwards = client.get(
        "/api/v1/exports/range.csv",
        params={"from": end, "to": start},
        headers=login(client, "manager"),
    )
    assert backwards.status_code == 422


def test_the_audit_log_is_readable_and_records_the_export(
    client: TestClient, recorded_shipment: str
) -> None:
    client.get(
        f"/api/v1/exports/shipments/{recorded_shipment}.csv", headers=login(client, "manager")
    )
    response = client.get(
        "/api/v1/audit/log",
        params={"action": "export.shipment"},
        headers=login(client, "manager"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] >= 1
    entry = body["entries"][0]
    assert entry["target"] == recorded_shipment
    assert entry["actor"] == "manager@northstar.test"
    assert entry["row_hash"]


def test_only_a_manager_reaches_the_record_room(
    client: TestClient, recorded_shipment: str
) -> None:
    for key in ("dispatcher", "driver"):
        response = client.get(
            f"/api/v1/exports/shipments/{recorded_shipment}.csv", headers=login(client, key)
        )
        assert response.status_code == 403, f"{key}: {response.text}"
