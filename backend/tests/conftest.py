"""Fixtures for the milestone-1 suite: a real app, a real database, real signatures."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.app.config import Settings
from backend.app.main import create_app

SECRET = "test-shared-secret"
ADMIN = "test-admin-token"
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def settings() -> Settings:
    return Settings(samsara_webhook_secret=SECRET, admin_bootstrap_token=ADMIN)


@pytest.fixture()
def app(settings: Settings, tmp_path: Path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'test.db'}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    return create_app(settings=settings, engine=engine)


@pytest.fixture()
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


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


def import_master(client: TestClient, *, summary: bool = True, token: str = ADMIN):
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
        "/api/v1/admin/vehicles/import", files=files, headers={"X-Admin-Token": token}
    )
