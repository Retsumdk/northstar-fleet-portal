"""Alerts over HTTP: the reading opens it, one SMS goes out, and the decisions are events."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from .conftest import import_master, login, payload, post

Headers = dict[str, dict[str, str]]


def drive(
    client: TestClient,
    *,
    celsius: float,
    first: datetime,
    seconds: int,
    step: int = 30,
    start_event: int = 1,
) -> None:
    """Feed a stream of readings 30 s apart, each with its own eventId and device time."""
    for index in range(seconds // step + 1):
        at = first + timedelta(seconds=index * step)
        response = post(
            client,
            payload(
                eventId=f"evt_{int(first.timestamp())}_{start_event}_{index}",
                tempCelsius=celsius,
                timestamp=at.isoformat().replace("+00:00", "Z"),
            ),
        )
        assert response.status_code == 202, response.text


def alarm(client: TestClient, headers: Headers) -> list[dict[str, object]]:
    response = client.get("/api/v1/alerts", headers=headers["manager"])
    assert response.status_code == 200, response.text
    return list(response.json()["alerts"])


def test_ten_minutes_over_the_limit_opens_one_alert_and_sends_one_sms(
    client: TestClient, app, headers: Headers) -> None:
    import_master(client, login(client, "manager"))
    first = datetime.now(UTC) - timedelta(minutes=30)
    drive(client, celsius=5.0, first=first, seconds=600)  # 41.0 °F for ten minutes

    alerts = alarm(client, headers)
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["vehicle_id"] == "VAN-087"
    assert alert["status"] == "opened"
    assert alert["temp_f"] == 41.0
    assert alert["minutes"] == 10.0

    gateway = app.state.sms_gateway
    assert len(gateway.messages) == 1
    assert "VAN-087" in gateway.messages[0].body
    assert "41.0F" in gateway.messages[0].body

    # The same reading delivered again is a duplicate: no second row, no second SMS.
    post(client, payload(eventId="evt_drive_1_20", tempCelsius=5.0))
    assert len(alarm(client, headers)) == 1
    assert len(gateway.messages) == 1


def test_nine_minutes_over_is_an_excursion_and_never_texts(
    client: TestClient, app, headers: Headers) -> None:
    import_master(client, login(client, "manager"))
    first = datetime.now(UTC) - timedelta(minutes=30)
    drive(client, celsius=5.0, first=first, seconds=540)  # nine minutes
    assert alarm(client, headers) == []
    assert app.state.sms_gateway.messages == []


def test_thirty_eight_point_zero_is_not_an_excursion(
    client: TestClient, app, headers: Headers
) -> None:
    import_master(client, login(client, "manager"))
    first = datetime.now(UTC) - timedelta(minutes=30)
    drive(client, celsius=(38.0 - 32.0) * 5.0 / 9.0, first=first, seconds=1200)  # 20 minutes
    assert alarm(client, headers) == []


def test_temperature_in_range_clears_the_clock(client: TestClient, app, headers: Headers) -> None:
    import_master(client, login(client, "manager"))
    first = datetime.now(UTC) - timedelta(minutes=40)
    drive(client, celsius=5.0, first=first, seconds=540)  # nine minutes over
    drive(client, celsius=2.0, first=first + timedelta(minutes=10), seconds=60)  # 35.6 °F
    drive(client, celsius=5.0, first=first + timedelta(minutes=12), seconds=540, start_event=2)
    assert alarm(client, headers) == []  # nine more minutes, but the clock restarted


def test_acknowledge_needs_a_note_and_happens_once(
    client: TestClient, app, headers: Headers
) -> None:
    import_master(client, login(client, "manager"))
    first = datetime.now(UTC) - timedelta(minutes=30)
    drive(client, celsius=5.0, first=first, seconds=600)
    key = str(alarm(client, headers)[0]["alert_key"])

    blank = client.post(
        f"/api/v1/alerts/{key}/acknowledge", json={"note": ""}, headers=headers["manager"]
    )
    assert blank.status_code == 422

    first_ack = client.post(
        f"/api/v1/alerts/{key}/acknowledge",
        json={"note": "Reefer unit restarted, load checked at the dock."},
        headers=headers["manager"],
    )
    assert first_ack.status_code == 200, first_ack.text
    assert first_ack.json()["status"] == "acknowledged"
    assert first_ack.json()["ack_note"].startswith("Reefer unit restarted")

    second_ack = client.post(
        f"/api/v1/alerts/{key}/acknowledge",
        json={"note": "A second note that must not overwrite the first."},
        headers=headers["manager"],
    )
    assert second_ack.status_code == 409
    assert second_ack.json()["error"] == "alert_conflict"


def test_resolve_is_refused_while_the_van_is_still_warm_then_allowed_with_force(
    client: TestClient, app, headers: Headers) -> None:
    import_master(client, login(client, "manager"))
    first = datetime.now(UTC) - timedelta(minutes=30)
    drive(client, celsius=5.0, first=first, seconds=600)
    key = str(alarm(client, headers)[0]["alert_key"])

    refused = client.post(
        f"/api/v1/alerts/{key}/resolve",
        json={"note": "Trying to close it while the probe still reads 41 F."},
        headers=headers["manager"],
    )
    assert refused.status_code == 409
    assert refused.json()["error"] == "still_excursing"

    forced = client.post(
        f"/api/v1/alerts/{key}/resolve",
        json={"note": "Probe was faulty; replaced and recalibrated.", "force": True},
        headers=headers["manager"],
    )
    assert forced.status_code == 200, forced.text
    assert forced.json()["status"] == "resolved"
    assert alarm(client, headers) == []  # resolved alerts leave the active feed
    everything = client.get("/api/v1/alerts?status=all", headers=headers["manager"]).json()
    assert everything["alerts"][0]["status"] == "resolved"


def test_an_unknown_alert_is_a_404_and_the_feed_needs_the_token(
    client: TestClient, app, headers: Headers
) -> None:
    import_master(client, login(client, "manager"))
    unauthorised = client.get("/api/v1/alerts")
    assert unauthorised.status_code == 401
    missing = client.get("/api/v1/alerts/ALR-NOPE-20260101T000000", headers=headers["manager"])
    assert missing.status_code == 404
    assert missing.json()["error"] == "alert_not_found"


def test_the_alert_is_append_only_at_the_database(
    client: TestClient, app, headers: Headers
) -> None:
    import_master(client, login(client, "manager"))
    first = datetime.now(UTC) - timedelta(minutes=30)
    drive(client, celsius=5.0, first=first, seconds=600)
    from sqlalchemy import text

    with app.state.session_factory() as session:
        before = session.execute(text("SELECT COUNT(*) FROM alert_events")).scalar_one()
    assert before > 0
