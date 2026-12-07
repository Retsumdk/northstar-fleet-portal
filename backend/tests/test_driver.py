"""REQ-03: one shift, one photo, one arrival, one signature, one honest hash.

Milestone 4's definition of done in DESIGN §6: the full shift happy path over the API, an
oversized or mislabelled image refused before it is stored, a POD signature that hashes to
bytes the blob store still holds, and a second open shift refused. Nothing here mocks the
database, the blob store or the token: the flow runs against a real SQLite file and a real
directory of content-addressed bytes.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from backend.app.api.driver import verify_pod_chain
from backend.app.models import PodRecord, Shift, Vehicle
from backend.app.storage.blobs import LocalBlobStore

from .conftest import import_master

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 48
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 52


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture()
def vehicles(client: TestClient, manager: dict[str, str], users) -> None:
    """The fixture master imported, with VAN-087 and VAN-104 assigned to the two drivers."""
    assert import_master(client, manager).status_code == 200
    with client.app.state.session_factory() as session:
        van87 = session.execute(
            select(Vehicle).where(Vehicle.vehicle_id == "VAN-087")
        ).scalar_one()
        van87.assigned_driver_id = users["driver"].id
        van104 = session.execute(
            select(Vehicle).where(Vehicle.vehicle_id == "VAN-104")
        ).scalar_one()
        van104.assigned_driver_id = users["other_driver"].id
        session.commit()


def shift_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "vehicle_id": "VAN-087",
        "pretrip_temp_f": 34.5,
        "photo_base64": b64(PNG),
        "photo_mime": "image/png",
        "route_name": "MD-Baltimore AM",
        "stops": [
            {"name": "Harbor Market", "lat": 39.28, "lng": -76.61},
            {"name": "Fells Point Grocer", "lat": 39.29, "lng": -76.59},
        ],
    }
    body.update(overrides)
    return body


def start(client: TestClient, driver: dict[str, str], **overrides: object):
    return client.post("/api/v1/driver/shifts/start", json=shift_body(**overrides), headers=driver)


def test_a_shift_starts_once_with_its_photo_and_temperature(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    response = start(client, driver)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["vehicle_id"] == "VAN-087"
    assert body["driver"] == "J. Carter"
    assert body["pretrip_temp_f"] == 34.5
    assert body["ended_at"] is None
    assert body["pretrip_photo_sha256"] == sha(PNG)
    assert body["shipment"]["route_name"] == "MD-Baltimore AM"
    assert body["shipment"]["status"] == "open"
    today = datetime.now(UTC).strftime("%Y%m%d")
    assert body["shipment"]["code"] == f"SHP-{today}-VAN-087-1"
    assert [stop["name"] for stop in body["stops"]] == ["Harbor Market", "Fells Point Grocer"]
    assert [stop["seq"] for stop in body["stops"]] == [1, 2]
    assert all(stop["arrived_at"] is None for stop in body["stops"])

    store: LocalBlobStore = client.app.state.blob_store
    stored, mime = store.get(body["pretrip_photo_sha256"])
    assert stored == PNG
    assert mime == "image/png"


def test_a_second_open_shift_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    assert start(client, driver).status_code == 200
    again = start(client, driver)
    assert again.status_code == 409
    assert "open shift" in again.json()["detail"]


def test_a_driver_cannot_open_a_shift_on_another_drivers_van(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    response = start(client, driver, vehicle_id="VAN-104")
    assert response.status_code == 403
    assert "another driver" in response.json()["detail"]


def test_an_unknown_vehicle_is_not_found(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    assert start(client, driver, vehicle_id="VAN-999").status_code == 404


def test_a_dispatcher_cannot_work_a_driver_shift(
    client: TestClient, dispatcher: dict[str, str], vehicles: None
) -> None:
    assert start(client, dispatcher).status_code == 403


def test_an_oversized_photo_is_refused_before_it_is_stored(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    big = PNG + b"\x00" * (5 * 1024 * 1024)
    response = start(client, driver, photo_base64=b64(big))
    assert response.status_code == 413
    store: LocalBlobStore = client.app.state.blob_store
    assert store.exists(sha(big)) is False
    with client.app.state.session_factory() as session:
        assert session.execute(select(Shift)).scalars().all() == []
    for path in Path(store.root).rglob("*"):
        assert path.name != sha(big)


def test_a_photo_that_is_not_the_type_it_claims_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    response = start(client, driver, photo_base64=b64(JPEG), photo_mime="image/png")
    assert response.status_code == 422
    assert "claims" in response.json()["detail"]


def test_an_unsupported_photo_type_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    assert start(client, driver, photo_mime="image/gif").status_code == 415


def test_a_photo_that_is_not_base64_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    assert start(client, driver, photo_base64="not base64 at all!!").status_code == 422


def test_an_implausible_pre_trip_temperature_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    assert start(client, driver, pretrip_temp_f=-41.0).status_code == 422
    assert start(client, driver, pretrip_temp_f=61.0).status_code == 422


def test_the_full_shift_happy_path(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    started = start(client, driver).json()
    stop = started["stops"][0]

    current = client.get("/api/v1/driver/shifts/current", headers=driver)
    assert current.status_code == 200
    assert current.json()["id"] == started["id"]

    arrived = client.post(f"/api/v1/driver/stops/{stop['id']}/arrive", headers=driver)
    assert arrived.status_code == 200
    assert arrived.json()["arrived_at"] is not None

    pod = client.post(
        f"/api/v1/driver/stops/{stop['id']}/pod",
        json={
            "recipient_name": "  A. Ruiz ",
            "signature_base64": b64(PNG),
            "signature_mime": "image/png",
            "lat": 39.2801,
            "lng": -76.6102,
        },
        headers=driver,
    )
    assert pod.status_code == 200, pod.text
    body = pod.json()
    assert body["recipient_name"] == "A. Ruiz"
    assert body["signature_sha256"] == sha(PNG)
    assert body["shipment_code"] == started["shipment"]["code"]

    store: LocalBlobStore = client.app.state.blob_store
    stored, mime = store.get(body["signature_sha256"])
    assert stored == PNG and mime == "image/png"

    refreshed = client.get("/api/v1/driver/shifts/current", headers=driver).json()
    assert refreshed["stops"][0]["recipient_name"] == "A. Ruiz"
    assert refreshed["stops"][0]["pod_at"] is not None

    ended = client.post("/api/v1/driver/shifts/end", headers=driver)
    assert ended.status_code == 200, ended.text
    assert ended.json()["ended_at"] is not None
    assert ended.json()["shipment"]["status"] == "closed"
    assert client.get("/api/v1/driver/shifts/current", headers=driver).status_code == 404


def test_a_second_arrival_keeps_the_first_time(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    stop = start(client, driver).json()["stops"][0]
    first = client.post(f"/api/v1/driver/stops/{stop['id']}/arrive", headers=driver).json()
    second = client.post(f"/api/v1/driver/stops/{stop['id']}/arrive", headers=driver)
    assert second.status_code == 200
    assert second.json()["arrived_at"] == first["arrived_at"]


def test_a_second_proof_of_delivery_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    stop = start(client, driver).json()["stops"][0]
    pod = {
        "recipient_name": "A. Ruiz",
        "signature_base64": b64(PNG),
        "signature_mime": "image/png",
    }
    first = client.post(f"/api/v1/driver/stops/{stop['id']}/pod", json=pod, headers=driver)
    assert first.status_code == 200
    twice = client.post(f"/api/v1/driver/stops/{stop['id']}/pod", json=pod, headers=driver)
    assert twice.status_code == 409


def test_another_driver_cannot_touch_this_shift(
    client: TestClient,
    driver: dict[str, str],
    other_driver: dict[str, str],
    vehicles: None,
) -> None:
    stop = start(client, driver).json()["stops"][0]
    refused = client.post(f"/api/v1/driver/stops/{stop['id']}/arrive", headers=other_driver)
    assert refused.status_code == 403
    pod = {
        "recipient_name": "A. Ruiz",
        "signature_base64": b64(PNG),
        "signature_mime": "image/png",
    }
    assert (
        client.post(f"/api/v1/driver/stops/{stop['id']}/pod", json=pod, headers=other_driver)
        .status_code
        == 403
    )


def test_a_stop_after_the_shift_ended_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    stop = start(client, driver).json()["stops"][0]
    assert client.post("/api/v1/driver/shifts/end", headers=driver).status_code == 200
    late = client.post(f"/api/v1/driver/stops/{stop['id']}/arrive", headers=driver)
    assert late.status_code == 409


def test_an_unknown_stop_is_not_found(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    start(client, driver)
    assert client.post("/api/v1/driver/stops/999999/arrive", headers=driver).status_code == 404


def test_a_signature_must_be_a_png(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    stop = start(client, driver).json()["stops"][0]
    wrong_type = client.post(
        f"/api/v1/driver/stops/{stop['id']}/pod",
        json={
            "recipient_name": "A. Ruiz",
            "signature_base64": b64(PNG),
            "signature_mime": "image/jpeg",
        },
        headers=driver,
    )
    assert wrong_type.status_code == 415
    mislabelled = client.post(
        f"/api/v1/driver/stops/{stop['id']}/pod",
        json={
            "recipient_name": "A. Ruiz",
            "signature_base64": b64(JPEG),
            "signature_mime": "image/png",
        },
        headers=driver,
    )
    assert mislabelled.status_code == 422


def test_an_oversized_signature_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    stop = start(client, driver).json()["stops"][0]
    big = PNG + b"\x00" * (200 * 1024)
    response = client.post(
        f"/api/v1/driver/stops/{stop['id']}/pod",
        json={
            "recipient_name": "A. Ruiz",
            "signature_base64": b64(big),
            "signature_mime": "image/png",
        },
        headers=driver,
    )
    assert response.status_code == 413
    assert client.app.state.blob_store.exists(sha(big)) is False


def test_the_pod_rows_form_one_chain_that_verifies(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    stops = start(client, driver).json()["stops"]
    for stop in stops:
        response = client.post(
            f"/api/v1/driver/stops/{stop['id']}/pod",
            json={
                "recipient_name": f"Recipient {stop['seq']}",
                "signature_base64": b64(PNG + bytes([stop["seq"]])),
                "signature_mime": "image/png",
            },
            headers=driver,
        )
        assert response.status_code == 200, response.text
    with client.app.state.session_factory() as session:
        rows = session.execute(select(PodRecord).order_by(PodRecord.id)).scalars().all()
        assert len(rows) == 2
        assert rows[0].prev_hash == ""
        assert rows[1].prev_hash == rows[0].row_hash
        ok, bad = verify_pod_chain(session)
        assert (ok, bad) == (True, None)


def test_ending_a_shift_that_is_not_open_is_refused(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    response = client.post("/api/v1/driver/shifts/end", headers=driver)
    assert response.status_code == 409


def test_a_stored_proof_of_delivery_cannot_be_edited_at_the_database(
    client: TestClient, driver: dict[str, str], vehicles: None
) -> None:
    stop = start(client, driver).json()["stops"][0]
    pod = {
        "recipient_name": "A. Ruiz",
        "signature_base64": b64(PNG),
        "signature_mime": "image/png",
    }
    podded = client.post(f"/api/v1/driver/stops/{stop['id']}/pod", json=pod, headers=driver)
    assert podded.status_code == 200
    with client.app.state.session_factory() as session, pytest.raises(Exception) as caught:
        session.execute(text("UPDATE pod_records SET recipient_name = 'someone else'"))
        session.commit()
    assert "append-only" in str(caught.value)
    with client.app.state.session_factory() as session:
        assert (
            session.execute(text("SELECT recipient_name FROM pod_records")).scalar_one()
            == "A. Ruiz"
        )
