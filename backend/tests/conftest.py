"""Fixtures for the suite: a real app, a real database, real signatures, real logins."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.models import User
from backend.app.security import (
    DISPATCHER,
    DRIVER,
    FLEET_MANAGER,
    create_user,
)

SECRET = "test-shared-secret"
JWT_SECRET = "test-jwt-secret-long-enough-for-hs256"

PASSWORDS = {
    "manager": "manager-password-1",
    "dispatcher": "dispatcher-password-1",
    "driver": "driver-password-1",
    "other_driver": "other-driver-password-1",
}

PEOPLE = {
    "manager": ("manager@northstar.test", "Dana Whitfield", FLEET_MANAGER),
    "dispatcher": ("dispatcher@northstar.test", "M. Okafor", DISPATCHER),
    "driver": ("driver@northstar.test", "J. Carter", DRIVER),
    "other_driver": ("other.driver@northstar.test", "R. Alvarez", DRIVER),
}

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        samsara_webhook_secret=SECRET,
        jwt_secret=JWT_SECRET,
        blob_dir=str(tmp_path / "blobs"),
        archive_dir=str(tmp_path / "archive"),
    )


@pytest.fixture()
def app(settings: Settings, tmp_path: Path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'test.db'}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    app = create_app(settings=settings, engine=engine)
    with app.state.session_factory() as session:
        for key, (email, name, role) in PEOPLE.items():
            create_user(session, email=email, password=PASSWORDS[key], name=name, role=role)
    return app


@pytest.fixture()
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def users(app) -> dict[str, User]:
    """The four seeded people, read back by email — one per role, two drivers."""
    with app.state.session_factory() as session:
        found = session.execute(select(User)).scalars().all()
    by_email = {user.email: user for user in found}
    return {key: by_email[email] for key, (email, _name, _role) in PEOPLE.items()}


def login(client: TestClient, key: str) -> dict[str, str]:
    email, _name, _role = PEOPLE[key]
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORDS[key]}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access']}"}


@pytest.fixture()
def manager(client: TestClient, users: dict[str, User]) -> dict[str, str]:
    return login(client, "manager")


@pytest.fixture()
def dispatcher(client: TestClient, users: dict[str, User]) -> dict[str, str]:
    return login(client, "dispatcher")


@pytest.fixture()
def driver(client: TestClient, users: dict[str, User]) -> dict[str, str]:
    return login(client, "driver")


@pytest.fixture()
def other_driver(client: TestClient, users: dict[str, User]) -> dict[str, str]:
    return login(client, "other_driver")


@pytest.fixture()
def headers(client: TestClient, users: dict[str, User]) -> dict[str, dict[str, str]]:
    """Every seeded person's Authorization header — one row of the route × role matrix."""
    return {key: login(client, key) for key in PEOPLE}


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "eventId": "evt_98a76b54c321",
        "eventType": "ReeferTelemetryUpdated",
        "vehicleId": "VAN-087",
        "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "tempCelsius": 5.0,
        "setPointCelsius": 2.2,
        "gpsCoords": {"lat": 39.2904, "lng": -76.6122, "speedMph": 54.2},
    }
    base.update(overrides)
    return base


def post(client: TestClient, data: object, *, secret: str = SECRET, timestamp: str | None = None):
    body = json.dumps(data).encode("utf-8")
    headers = {"X-Samsara-Signature": sign(body, secret)}
    if timestamp is not None:
        headers["X-Samsara-Timestamp"] = timestamp
    return client.post("/api/v1/webhooks/samsara", content=body, headers=headers)


def import_master(
    client: TestClient,
    manager: dict[str, str],
    *,
    summary: bool = True,
):
    """Import the fixture master as the fleet manager — the import is a manager's action."""
    files = {
        "file": (
            "vehicle_master.csv",
            (FIXTURES / "vehicle_master_sample.csv").read_bytes(),
            "text/csv",
        )
    }
    if summary:
        files["corridor_summary"] = (
            "corridor_summary.csv",
            (FIXTURES / "corridor_summary_sample.csv").read_bytes(),
            "text/csv",
        )
    return client.post(
        "/api/v1/admin/vehicles/import", files=files, headers=manager
    )
