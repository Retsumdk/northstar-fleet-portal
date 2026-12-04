# Northstar Fleet Dispatch & Cold-Chain Alert Portal

Dispatch console and driver check-in for 35 refrigerated vans: live temperature, sustained
excursion alerts, and immutable records for FSMA-style traceability.

**Status: milestone 1 of 7 (foundation + ingest).** The API accepts attested Samsara telemetry,
imports the vehicle master, stores readings append-only and quarantines payloads it cannot
attribute. Thresholds, alerts, roles, the driver flow, exports and the UI follow in later
milestones.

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
header `X-Admin-Token`) takes the client's sheet as CSV. Columns: Vehicle ID, VIN, Samsara Device ID,
Assigned Driver, Driver Phone, Primary Corridor, Target Temp (°F). The live columns (Current Temp,
Temp Delta, Compliance Status) are formulas and are not written to the master — the observed
temperature is read only to check the hand-made Corridor_Summary, whose disagreements with the rows
are reported as warnings instead of being trusted.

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
