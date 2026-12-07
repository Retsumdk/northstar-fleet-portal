"""The primary flow, driven over HTTP against a server that is already running.

This is the cold-clone rehearsal's smoke test (`tests/e2e/run_e2e.sh` boots uvicorn, then calls
this). It touches only what a client would: the health probe, a sign-in, the webhook a receivable
sensor posts to, the fleet board, the alert feed, an acknowledgement with a note, and the export.
Nothing is imported from the application — if a route moves, this notices.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8000")
SECRET = os.environ["SAMSARA_WEBHOOK_SECRET"]
MANAGER = ("manager@northstar.test", "manager-password-1")
NOTE = "Reefer unit restarted at the dock; load checked and re-sealed."
CSV = (
    Path(__file__).resolve().parents[2]
    / "backend"
    / "tests"
    / "fixtures"
    / "vehicle_master_sample.csv"
)

failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"PASS  {label}")
    else:
        failures.append(label)
        print(f"FAIL  {label}{' — ' + detail if detail else ''}")


def wait_for_health(client: httpx.Client) -> None:
    for _ in range(60):
        try:
            if client.get("/healthz").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit("the server never answered /healthz")


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=30.0) as client:
        wait_for_health(client)

        token = client.post(
            "/api/v1/auth/login", json={"email": MANAGER[0], "password": MANAGER[1]}
        )
        check("a fleet manager can sign in", token.status_code == 200, token.text[:200])
        if token.status_code != 200:
            return 1
        auth = {"Authorization": f"Bearer {token.json()['access']}"}

        with CSV.open("rb") as handle:
            imported = client.post(
                "/api/v1/admin/vehicles/import",
                files={"file": ("vehicle_master.csv", handle, "text/csv")},
                headers=auth,
            )
        check("the vehicle master imports", imported.status_code == 200, imported.text[:200])

        start = datetime.now(UTC) - timedelta(seconds=30 * 21)
        accepted = 0
        for index in range(21):
            body = json.dumps(
                {
                    "eventId": f"evt_e2e_{index:03d}",
                    "eventType": "ReeferTelemetryUpdated",
                    "vehicleId": "VAN-087",
                    "timestamp": (start + timedelta(seconds=30 * index))
                    .isoformat()
                    .replace("+00:00", "Z"),
                    "tempCelsius": 5.0,
                    "setPointCelsius": 2.2,
                    "gpsCoords": {"lat": 39.2904, "lng": -76.6122, "speedMph": 54.2},
                }
            ).encode()
            response = client.post(
                "/api/v1/webhooks/samsara",
                content=body,
                headers={
                    "X-Samsara-Signature": sign(body),
                    "X-Samsara-Timestamp": str(int(time.time())),
                    "Content-Type": "application/json",
                },
            )
            accepted += 1 if response.status_code == 202 else 0
        check(
            "twenty-one signed readings are accepted (202)", accepted == 21, f"{accepted} accepted"
        )

        replay = client.post(
            "/api/v1/webhooks/samsara",
            content=body,
            headers={
                "X-Samsara-Signature": sign(body),
                "X-Samsara-Timestamp": str(int(time.time())),
                "Content-Type": "application/json",
            },
        )
        check(
            "the same event again is a duplicate, not a second row",
            replay.status_code in (200, 202, 409) and "duplicate" in replay.text,
            replay.text[:200],
        )

        unsigned = client.post("/api/v1/webhooks/samsara", content=body)
        check("an unsigned payload is refused", unsigned.status_code == 401, unsigned.text[:200])

        alerts = client.get("/api/v1/alerts", headers=auth).json()["alerts"]
        check(
            "ten minutes above 38 °F opened exactly one alert",
            len(alerts) == 1,
            json.dumps(alerts)[:300],
        )
        if not alerts:
            return 1
        alert = alerts[0]
        check(
            "the alert names VAN-087 at 41.0 °F",
            alert["vehicle_id"] == "VAN-087" and alert["temp_f"] == 41.0,
            json.dumps(alert)[:300],
        )
        check("its clock reads ten minutes", float(alert["minutes"]) >= 10.0, str(alert["minutes"]))

        fleet = client.get("/api/v1/fleet", headers=auth).json()
        rows = fleet.get("vehicles", fleet.get("fleet", []))
        van = next((row for row in rows if row.get("vehicle_id") == "VAN-087"), None)
        check(
            "the fleet board shows VAN-087 in ALERT",
            bool(van) and van.get("state") == "ALERT",
            json.dumps(van)[:300] if van else "no row",
        )

        key = alert["alert_key"]
        blank = client.post(f"/api/v1/alerts/{key}/acknowledge", json={"note": ""}, headers=auth)
        check(
            "an acknowledgement without a note is refused",
            blank.status_code == 422,
            blank.text[:200],
        )

        acked = client.post(f"/api/v1/alerts/{key}/acknowledge", json={"note": NOTE}, headers=auth)
        check(
            "the acknowledgement is recorded with its note",
            acked.status_code == 200 and acked.json().get("ack_note", "").startswith("Reefer unit"),
            acked.text[:300],
        )

        again = client.get("/api/v1/alerts", headers=auth).json()["alerts"][0]
        check(
            "the feed keeps the note",
            again["status"] == "acknowledged" and NOTE[:20] in str(again.get("ack_note", "")),
            json.dumps(again)[:300],
        )

        export = client.get(
            "/api/v1/exports/range.csv",
            params={
                "from": (datetime.now(UTC) - timedelta(hours=2)).isoformat(),
                "to": (datetime.now(UTC) + timedelta(minutes=1)).isoformat(),
            },
            headers=auth,
        )
        lines = export.text.strip().splitlines() if export.status_code == 200 else []
        check(
            "the manager's range export is a CSV with the readings in it",
            export.status_code == 200
            and lines[0].startswith("received_at,device_ts,vehicle_id")
            and len(lines) > 21
            and "VAN-087" in export.text,
            export.text[:200],
        )

        audit = client.get("/api/v1/audit/verify", headers=auth)
        check(
            "the record's hash chain verifies",
            audit.status_code == 200 and audit.json().get("ok") is True,
            audit.text[:300],
        )

        screens = client.get("/ui")
        check(
            "the dispatcher screen answers",
            screens.status_code == 200 and "VAN-087" in screens.text,
            screens.text[:120],
        )

    print()
    if failures:
        print(f"RESULT: FAIL: {len(failures)} check(s) failed — {failures[0]}")
        return 1
    print("RESULT: PASS: the primary flow works over HTTP")
    return 0


if __name__ == "__main__":
    sys.exit(main())
