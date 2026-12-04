"""The evidence tables refuse change at the database, and every row carries a chain link."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from .conftest import import_master, login, payload, post


def _seed(client: TestClient) -> None:
    assert import_master(client, login(client, "manager")).status_code == 200
    assert post(client, payload()).json()["status"] == "accepted"


def test_update_on_telemetry_readings_is_refused(client: TestClient, app) -> None:
    _seed(client)
    with app.state.session_factory() as session, pytest.raises(Exception) as caught:
        session.execute(text("UPDATE telemetry_readings SET temp_c = 0"))
        session.commit()
    assert "append-only" in str(caught.value)
    with app.state.session_factory() as session:
        assert session.execute(text("SELECT temp_c FROM telemetry_readings")).scalar_one() == 5.0


def test_delete_on_telemetry_readings_is_refused(client: TestClient, app) -> None:
    _seed(client)
    with app.state.session_factory() as session, pytest.raises(Exception) as caught:
        session.execute(text("DELETE FROM telemetry_readings"))
        session.commit()
    assert "append-only" in str(caught.value)
    with app.state.session_factory() as session:
        assert session.execute(text("SELECT COUNT(*) FROM telemetry_readings")).scalar_one() == 1


def test_readings_are_chained(client: TestClient, app) -> None:
    _seed(client)
    assert (
        post(client, payload(eventId="evt_second", tempCelsius=4.0)).json()["status"] == "accepted"
    )
    with app.state.session_factory() as session:
        rows = session.execute(
            text("SELECT prev_hash, row_hash FROM telemetry_readings ORDER BY id")
        ).all()
    assert rows[0].prev_hash == ""
    assert len(rows[0].row_hash) == 64 and rows[0].row_hash.strip("0123456789abcdef") == ""
    assert rows[1].prev_hash == rows[0].row_hash
    assert rows[1].row_hash != rows[0].row_hash
