# Northstar Fleet Dispatch & Cold-Chain Alert Portal

Dispatch console and driver check-in for 35 refrigerated vans: live temperature, sustained
excursion alerts, and immutable records for FSMA-style traceability.

**Status: milestone 4 of 7 (the driver's day).** The API accepts attested Samsara telemetry,
imports the vehicle master, stores readings append-only, and runs the cold-chain rule (one alert and
one SMS after ten minutes above 38 °F). Every route needs a signed-in user; `GET /fleet` answers the
dispatcher's board for 35 vans. A driver can now open a shift with a pre-trip temperature and photo,
stamp arrivals, and sign for a delivery — the signature and its hash are stored as evidence. FSMA
exports and the UI follow in later milestones.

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

## The driver's day

A driver's account works one route at a time. Every call takes the driver's own bearer token.

```
POST /api/v1/driver/shifts/start
  {"vehicle_id":"VAN-087","pretrip_temp_f":34.5,
   "photo_base64":"<base64 JPEG/PNG/HEIC>","photo_mime":"image/jpeg",
   "route_name":"MD-Baltimore AM",
   "stops":[{"name":"Harbor Market","lat":39.28,"lng":-76.61}]}
POST /api/v1/driver/stops/{stop_id}/arrive
POST /api/v1/driver/stops/{stop_id}/pod
  {"recipient_name":"A. Ruiz","signature_base64":"<base64 PNG>","signature_mime":"image/png"}
POST /api/v1/driver/shifts/end
GET  /api/v1/driver/shifts/current      # the open shift, its shipment and its stops
```

One driver may hold one open shift; a second start is refused with `409`, as is a shift on a van
assigned to somebody else (`403`) or a stop that belongs to another driver (`403`). A pre-trip photo
over 5 MB is refused before it is stored (`413`), an unsupported type is `415`, and bytes that do not
match the declared image type are `422` — the store never keeps a file under a lie. Each shift opens
one shipment (`SHP-YYYYMMDD-<van>-<n>`) that the FSMA exports will be cut by.

Photos and signatures live in a content-addressed blob store: the file is named by the SHA-256 of its
bytes, and the database row records that hash, so a swapped file is detectable. `BLOB_STORE=local`
(the default) writes under `BLOB_DIR`; `BLOB_STORE=s3` writes to `BLOB_BUCKET` in `AWS_REGION` with
SigV4, no AWS SDK needed. Proof-of-delivery rows are append-only and hash-chained like telemetry.

## Evidence, not just records

`telemetry_readings`, `quarantine_events`, `pod_records` and `audit_log` are append-only: UPDATE,
DELETE and TRUNCATE are refused by database triggers, and each row carries a SHA-256 hash chained to
the previous row, so an edit made with database access is detectable. Readings are never purged
inside the 24-month retention window.

## The screens

The API ships with the screens a dispatcher, a driver and a fleet manager actually use, served by the
same process at `/ui` (the root `/` redirects there). The page is a public shell: everything it shows
is fetched from the permission-guarded API with the signed-in user's token, so nothing is readable
without one, and every write goes through the same server-side checks the tests exercise.

- **Dispatcher** — a red banner for every open alert, a Leaflet map over OpenStreetMap tiles with pins
  coloured by state, the same fleet as a table (35 vans, warmest and most urgent first), and a text
  list of exactly what the map shows, so the screen still works where tiles cannot load. Acknowledge
  opens a dialog that requires a written note; the note appears in the feed and in the shipment export.
- **Driver** — a phone-sized page: start the shift with the reefer photo and temperature, arrive at a
  stop, sign on the canvas, save the proof of delivery, end the shift.
- **Fleet manager** — FSMA reports: vehicle master import with a report of every rejected row, audit
  chain verification (each chain, its rows, the first bad row), per-shipment JSON/CSV/PDF export and
  the retention purge (rehearsal first).

`backend/tests/test_ui_browser.py` drives the real screens in Chromium: a dispatcher signs in, sees
VAN-087 red, acknowledges with a note and reads it back in the feed; a phone viewport starts a shift,
arrives and captures a signature; axe-core reports no serious or critical violations.

## The screens

`GET /ui` serves one page for all three roles; the shell is public and every call it makes goes through
the same permission matrix as the API, so a driver sees their own shift and nothing else.

- **Dispatcher** — red banner for every open alert, a Leaflet map whose pins match the table, a written
  text equivalent of the map state for screen readers and for a browser where tiles are blocked, the
  fleet table sorted warmest first, and the alert feed. *Acknowledge & log note* opens a dialog; the note
  is required and is appended as a new event, never an edit.
- **Driver, at phone width** — one shift a day: pre-trip photo of the reefer display and its temperature,
  the stop list with *I have arrived*, and a signature pad that posts the proof of delivery.
- **Fleet manager** — vehicle master import with its rejection report, chain verification, per-shipment
  JSON/CSV/PDF export and the retention rehearsal.

`backend/tests/test_ui_browser.py` drives the dispatcher flow and the driver flow in Chromium at phone
width and runs axe-core over the rendered page (no serious or critical findings).

## Tests

```bash
python -m pytest --cov=backend.app          # unit + integration + the Playwright screens
ruff check . && mypy --strict backend/app
```

The browser tests need a Chromium build (`python -m playwright install chromium`); without one they
skip rather than fail, so the API suite stays runnable on a bare machine.
