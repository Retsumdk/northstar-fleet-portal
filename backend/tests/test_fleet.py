"""The fleet board: 35 vans answer in one call, even over a day of stored readings.

DESIGN M3: "`/fleet` answers < 200 ms for 35 vans over 100 k stored readings", a driver reads
only their own vehicle, and a van that has gone quiet is `STALE` rather than healthy.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.models import TelemetryReading, User, Vehicle, VehicleStateRow

from .conftest import login

VANS = 35
READINGS = 100_000
BASE = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def seed_fleet(client: TestClient) -> None:
    """35 vans, one cursor row each, and 100 k readings spread evenly across them."""
    app = client.app
    with app.state.session_factory() as session:
        driver = session.execute(select(User).where(User.role == "driver")).scalars().first()
        vehicles = []
        for index in range(VANS):
            vehicle = Vehicle(
                vehicle_id=f"VAN-{index:03d}",
                vin=f"1FTBW2CM5MKA{index:05d}",
                samsara_device_id=f"SAM-{index:05d}",
                corridor="MD-Baltimore" if index % 2 == 0 else "VA-Fairfax",
                target_temp_f=35.0,
                assigned_driver_name=f"Driver {index}",
                assigned_driver_id=driver.id if index == 0 and driver is not None else None,
            )
            session.add(vehicle)
            vehicles.append(vehicle)
        session.flush()

        states = {
            0: ("OK", timedelta(seconds=20), 2.2),     # fresh, in range
            1: ("OK", timedelta(minutes=30), 36.6),    # silent: must read STALE
            2: ("ALERT", timedelta(seconds=30), 41.0),  # an open alert, still reporting
            3: ("WATCH", timedelta(seconds=45), 37.4),  # amber band
        }
        for index, (state, age, temp_c) in states.items():
            session.add(
                VehicleStateRow(
                    vehicle_pk=vehicles[index].id,
                    state=state,
                    last_at=datetime.now(UTC) - age,
                    last_temp_f=round(temp_c * 9 / 5 + 32, 1),
                    excursion_seconds=600.0 if state == "ALERT" else 0.0,
                    last_lat=39.29 + index / 100,
                    last_lng=-76.61 - index / 100,
                    recent="[]",
                )
            )

        rows = []
        per_van = READINGS // VANS
        for index, vehicle in enumerate(vehicles):
            for n in range(per_van):
                temp_c = 2.0 + (n % 7) / 10
                rows.append(
                    {
                        "event_id": f"evt_{index}_{n}",
                        "vehicle_pk": vehicle.id,
                        "device_ts": BASE - timedelta(seconds=30 * n),
                        "received_at": BASE,
                        "temp_c": temp_c,
                        "temp_f": round(temp_c * 9 / 5 + 32, 1),
                        "setpoint_c": 2.2,
                        "lat": 39.29,
                        "lng": -76.61,
                        "speed_mph": 54.2,
                        "prev_hash": "",
                        "row_hash": "",
                    }
                )
            if len(rows) >= 5_000:
                session.execute(TelemetryReading.__table__.insert(), rows)
                rows = []
        if rows:
            session.execute(TelemetryReading.__table__.insert(), rows)
        session.commit()


def test_the_fleet_board_lists_every_van_with_its_state_and_age(client: TestClient) -> None:
    seed_fleet(client)
    response = client.get("/api/v1/fleet", headers=login(client, "manager"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == VANS
    assert len(body["fleet"]) == VANS
    by_id = {row["vehicle_id"]: row for row in body["fleet"]}
    assert by_id["VAN-000"]["state"] == "OK"
    assert by_id["VAN-000"]["temp_f"] == 36.0
    assert by_id["VAN-000"]["age_s"] is not None and by_id["VAN-000"]["age_s"] < 120
    assert by_id["VAN-000"]["lat"] is not None
    assert by_id["VAN-001"]["state"] == "STALE"  # silent for 30 minutes
    assert by_id["VAN-002"]["state"] == "ALERT"
    assert by_id["VAN-002"]["excursion_minutes"] == 10.0
    assert by_id["VAN-003"]["state"] == "WATCH"
    assert by_id["VAN-030"]["state"] == "NO_DATA"  # never heard from
    assert by_id["VAN-030"]["age_s"] is None
    assert by_id["VAN-000"]["driver"] == "J. Carter"  # the user, named by the account


def test_the_fleet_board_filters_by_corridor_and_state(client: TestClient) -> None:
    seed_fleet(client)
    manager = login(client, "manager")
    fairfax = client.get("/api/v1/fleet?corridor=va-fairfax", headers=manager).json()
    assert fairfax["count"] == 17
    assert {row["corridor"] for row in fairfax["fleet"]} == {"VA-Fairfax"}

    alerts = client.get("/api/v1/fleet?state=ALERT", headers=manager).json()
    assert [row["vehicle_id"] for row in alerts["fleet"]] == ["VAN-002"]

    none = client.get("/api/v1/fleet?state=EXCURSION", headers=manager).json()
    assert none["count"] == 0 and none["fleet"] == []


def test_the_fleet_board_answers_in_under_200ms_over_100k_readings(client: TestClient) -> None:
    seed_fleet(client)
    manager = login(client, "manager")
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        response = client.get("/api/v1/fleet", headers=manager)
        timings.append(time.perf_counter() - started)
        assert response.status_code == 200
    best = min(timings)
    assert best < 0.2, f"/fleet took {best * 1000:.0f} ms over {READINGS} readings"


def test_a_driver_reads_their_own_vehicle_and_no_other(client: TestClient) -> None:
    seed_fleet(client)
    driver = login(client, "driver")
    own = client.get("/api/v1/vehicles/VAN-000/telemetry", headers=driver)
    assert own.status_code == 200, own.text
    assert own.json()["vehicle_id"] == "VAN-000"
    assert own.json()["count"] > 0
    assert own.json()["readings"][0]["at"] >= own.json()["readings"][-1]["at"]  # newest first

    other = client.get("/api/v1/vehicles/VAN-001/telemetry", headers=driver)
    assert other.status_code == 403

    dispatcher = login(client, "dispatcher")
    assert client.get("/api/v1/vehicles/VAN-001/telemetry", headers=dispatcher).status_code == 200
    assert client.get("/api/v1/vehicles/VAN-999/telemetry", headers=dispatcher).status_code == 404


def test_telemetry_pages_by_time_and_refuses_an_unzoned_instant(client: TestClient) -> None:
    seed_fleet(client)
    manager = login(client, "manager")
    since = (BASE - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    page = client.get(
        f"/api/v1/vehicles/VAN-000/telemetry?from={since}&limit=5", headers=manager
    )
    assert page.status_code == 200
    assert page.json()["count"] == 5
    assert all(row["at"] >= since for row in page.json()["readings"])

    naive = client.get(
        "/api/v1/vehicles/VAN-000/telemetry?from=2026-12-04T12:00:00", headers=manager
    )
    assert naive.status_code == 422
    assert "timezone" in naive.json()["detail"]
