# Northstar Fleet Dispatch & Cold-Chain Alert Portal

Dispatch console and driver check-in for 35 refrigerated vans: live temperature, sustained
excursion alerts, and immutable records for FSMA-style traceability.

**Status: milestone 3 of 7 (auth, roles and the fleet board).** The API accepts attested Samsara
telemetry, imports the vehicle master, stores readings append-only, quarantines payloads it cannot
attribute, and runs the cold-chain rule (one alert and one SMS after ten minutes above 38 °F).
Every route now needs a signed-in user, and `GET /fleet` answers the dispatcher's board: 35 vans
with temperature, state, driver, position and the age of the last reading. The driver check-in
flow, FSMA exports and the UI follow in later milestones.

## Run it

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # then set the two secrets
uvicorn backend.app.main:app --reload
```

`GET /healthz` answers `{"status":"ok"}`; `GET /readyz` touches the database. Interactive API
docs at `/api/docs`.

SQLite is the default so the API starts with no services; set `DATABASE_URL` for PostgreSQL.

## The inbound webhook

`POST /api/v1/webhooks/samsara` takes the payload from the client's RFP §3:

```json
{"eventId":"evt_98a76b54c321","eventType":"ReeferTelemetryUpdated","vehicleId":"VAN-087",
 "timestamp":"2026-12-03T14:22:00Z","tempCelsius":5.0,"setPointCelsius":2.2,
 "gpsCoords":{"lat":39.2904,"lng":-76.6122,"speedMph":54.2}}
```

- `X-Samsara-Signature: sha256=<hex>` — HMAC-SHA256 of the raw body with `SAMSARA_WEBHOOK_SECRET`.
  Missing or wrong signature is `401`; with no secret configured the route refuses with `503`.
- `X-Samsara-Timestamp` — unix seconds; outside a 5-minute window is `401` (replay).
- Same `eventId` twice is one row, answered `duplicate`.
- A `vehicleId` matching neither the Vehicle ID nor the Samsara Device ID is stored in
  `quarantine_events` and answered `quarantined` — never dropped, never alerted.
- Celsius is stored raw; Fahrenheit is derived and rounded to 0.1 °F.

## The vehicle master

`POST /api/v1/admin/vehicles/import` (multipart: `file`, optional `corridor_summary`, `?dry_run=true`,
with the bearer token of a fleet manager) takes the client's sheet as CSV. Columns: Vehicle ID, VIN, Samsara Device ID,
Assigned Driver, Driver Phone, Primary Corridor, Target Temp (°F). The live columns (Current Temp,
Temp Delta, Compliance Status) are formulas and are not written to the master — the observed
temperature is read only to check the hand-made Corridor_Summary, whose disagreements with the rows
are reported as warnings instead of being trusted.

## Signing in

`POST /api/v1/auth/login` takes `{"email", "password"}` and answers a 15-minute access token and a
7-day refresh token (`POST /api/v1/auth/refresh` renews them; `GET /api/v1/auth/me` returns the
caller). Passwords are argon2id; five failed sign-ins lock the account for fifteen minutes.

Three roles: **driver** (own assigned vehicle only), **dispatcher** (fleet board, alerts,
acknowledge and resolve) and **fleet_manager** (everything a dispatcher can, plus the vehicle
import and the user list). `security.PERMISSIONS` is the one table every route is checked
against — an endpoint that is not in it is refused, so a new route cannot go live unguarded. The
suite calls every route as every role and as an anonymous caller.

Create the first manager (there is no unauthenticated admin route by design):

```bash
python -m backend.app.cli create-user --email you@example.com --name "Your Name" \
  --role fleet_manager --password 'a long passphrase'
curl -s localhost:8000/api/v1/auth/login -H 'content-type: application/json' \
  -d '{"email":"you@example.com","password":"a long passphrase"}'
```

## The fleet board

`GET /api/v1/fleet` answers one row per active van — vehicle, driver, corridor, `temp_f`, `state`
(`OK` / `WATCH` / `EXCURSION` / `ALERT` / `STALE` / `NO_DATA`), `excursion_minutes`, `last_ts`,
`age_s`, `lat`, `lng` — with `?corridor=` and `?state=` filters. It reads the derived cursor, not
the telemetry archive, so it stays under 200 ms for 35 vans over 100 000 stored readings (asserted
in `backend/tests/test_fleet.py`). A van that has gone quiet shows `STALE` the moment its age
passes the gap the rule tolerates, and a van never heard from shows `NO_DATA` rather than looking
healthy.

`GET /api/v1/vehicles/{id}/telemetry?from=&to=&limit=` pages one van's readings newest first; a
driver may read only the vehicle they are assigned to.

## Evidence, not just records

`telemetry_readings`, `quarantine_events` and `audit_log` are append-only: UPDATE, DELETE and
TRUNCATE are refused by database triggers, and each row carries a SHA-256 hash chained to the
previous row, so an edit made with database access is detectable. Readings are never purged inside
the 24-month retention window.

## Tests

```bash
python -m pytest --cov=backend.app
ruff check . && mypy backend/app
```
