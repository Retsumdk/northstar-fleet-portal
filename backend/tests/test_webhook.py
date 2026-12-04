"""The Samsara webhook: authenticated, idempotent, and quarantining what it cannot attribute."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from backend.app.config import Settings
from backend.app.main import create_app

from .conftest import import_master, login, payload, post, sign


def _count(app, table: str) -> int:
    with app.state.session_factory() as session:
        return int(session.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one())


def test_the_rfp_payload_is_accepted_and_stored_once(client: TestClient, app) -> None:
    assert import_master(client, login(client, "manager")).status_code == 200
    response = post(client, payload())
    assert response.status_code == 202
    assert response.json() == {"eventId": "evt_98a76b54c321", "status": "accepted"}
    assert _count(app, "telemetry_readings") == 1
    with app.state.session_factory() as session:
        row = session.execute(
            text("SELECT temp_c, temp_f, lat, lng, speed_mph FROM telemetry_readings")
        ).one()
    assert row.temp_c == 5.0
    assert row.temp_f == 41.0
    assert row.lat == 39.2904 and row.lng == -76.6122
    assert row.speed_mph == 54.2


def test_the_same_event_twice_is_one_row(client: TestClient, app) -> None:
    import_master(client, login(client, "manager"))
    assert post(client, payload()).json()["status"] == "accepted"
    second = post(client, payload(tempCelsius=6.0))
    assert second.status_code == 202
    assert second.json()["status"] == "duplicate"
    assert _count(app, "telemetry_readings") == 1, "a re-delivered event must not append"


def test_a_bad_signature_is_refused(client: TestClient, app) -> None:
    import_master(client, login(client, "manager"))
    response = post(client, payload(), secret="not-the-secret")
    assert response.status_code == 401
    assert response.json()["error"] == "bad_signature"
    assert _count(app, "telemetry_readings") == 0


def test_a_missing_signature_is_refused(client: TestClient) -> None:
    body = json.dumps(payload()).encode()
    response = client.post("/api/v1/webhooks/samsara", content=body)
    assert response.status_code == 401


def test_an_unconfigured_secret_refuses_rather_than_accepts(tmp_path) -> None:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'open.db'}", future=True)
    app = create_app(settings=Settings(samsara_webhook_secret=None), engine=engine)
    with TestClient(app) as open_client:
        body = json.dumps(payload()).encode()
        response = open_client.post(
            "/api/v1/webhooks/samsara",
            content=body,
            headers={"X-Samsara-Signature": sign(body)},
        )
    assert response.status_code == 503
    assert response.json()["error"] == "webhook_secret_not_configured"


def test_a_stale_timestamp_is_a_replay(client: TestClient) -> None:
    import_master(client, login(client, "manager"))
    old = str(int((datetime.now(UTC) - timedelta(minutes=10)).timestamp()))
    response = post(client, payload(), timestamp=old)
    assert response.status_code == 401
    assert response.json()["error"] == "stale_timestamp"


def test_a_fresh_timestamp_is_accepted(client: TestClient) -> None:
    import_master(client, login(client, "manager"))
    now = str(int(datetime.now(UTC).timestamp()))
    assert post(client, payload(), timestamp=now).status_code == 202


def test_an_unknown_vehicle_is_quarantined_not_dropped(client: TestClient, app) -> None:
    import_master(client, login(client, "manager"))
    response = post(client, payload(vehicleId="VAN-999", eventId="evt_unknown_1"))
    assert response.status_code == 202
    assert response.json()["status"] == "quarantined"
    assert _count(app, "telemetry_readings") == 0
    assert _count(app, "quarantine_events") == 1
    with app.state.session_factory() as session:
        row = session.execute(
            text("SELECT vehicle_ref, event_id, reason FROM quarantine_events")
        ).one()
    assert row.vehicle_ref == "VAN-999"
    assert row.event_id == "evt_unknown_1"
    assert "unknown vehicle" in row.reason


def test_the_samsara_device_id_resolves_too(client: TestClient, app) -> None:
    import_master(client, login(client, "manager"))
    response = post(client, payload(vehicleId="SAM-88410", eventId="evt_by_device"))
    assert response.json()["status"] == "accepted"
    with app.state.session_factory() as session:
        vehicle_id = session.execute(
            text(
                "SELECT v.vehicle_id FROM telemetry_readings t "
                "JOIN vehicles v ON v.id = t.vehicle_pk"
            )
        ).scalar_one()
    assert vehicle_id == "VAN-087"


def test_an_oversized_body_is_413(client: TestClient) -> None:
    big = json.dumps(payload(padding="x" * 70_000)).encode()
    response = client.post(
        "/api/v1/webhooks/samsara",
        content=big,
        headers={"X-Samsara-Signature": sign(big)},
    )
    assert response.status_code == 413


def test_malformed_json_is_400(client: TestClient) -> None:
    body = b'{"eventId": "evt_1", '
    response = client.post(
        "/api/v1/webhooks/samsara", content=body, headers={"X-Samsara-Signature": sign(body)}
    )
    assert response.status_code == 400


def test_a_payload_without_gps_is_refused(client: TestClient) -> None:
    import_master(client, login(client, "manager"))
    data = payload(eventId="evt_no_gps")
    del data["gpsCoords"]
    response = post(client, data)
    assert response.status_code == 400
    assert "documented schema" in response.json()["detail"]


def test_a_timestamp_far_in_the_future_is_refused(client: TestClient) -> None:
    import_master(client, login(client, "manager"))
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    response = post(client, payload(timestamp=future))
    assert response.status_code == 400
    assert "future" in response.json()["detail"]


def test_health_and_readiness_answer(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}
