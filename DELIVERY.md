# Delivery — Fleet Dispatch & Cold-Chain Alert Portal

**Client:** Northstar Logistics Group
**Job:** JOB-MX8IMLT5-70Y86
**Delivered:** 2026-12-10
**Independent review:** PASS, 93/100 (review round 3, on the commit below)

## The two links

| | |
|---|---|
| **Source code (private):** | https://github.com/Retsumdk/northstar-fleet-portal |
| **Live public demo:** | https://retsumdk.github.io/northstar-fleet-demo/ |

The demo plays the same cold-chain rule as the product — a test drives the browser copy and the
Python copy through the same scenario and refuses to let them disagree — in your browser: eight vans on a dispatcher board, a sustained 41 °F excursion, an alert at exactly ten
minutes, an acknowledgement that becomes part of the record, and a CSV export you can read back row by
row. It is a static simulation — no data leaves the browser and there is no backend behind it. The
real product is the FastAPI application in the source repository.

## What shipped

All ten brief requirements are implemented. `REVIEW.md` carries the requirement-by-requirement table
with the evidence for each; in short:

- **Dispatcher dashboard** (`/ui`) — active vehicles, assigned routes, corridor, live cargo
  temperature, state per van, last reading and position, refreshing on a 15-second cycle. Honest
  `STALE` and `NO_DATA` states instead of a stale number pretending to be live.
- **Sustained-excursion alerting** — one alert (and one SMS) after more than ten minutes above 38 °F,
  never one per reading. A dip resets the clock, and a gap longer than two minutes pauses it rather
  than counting through silence. Acknowledgement is refused without a written corrective action, and
  is itself an event in the feed.
- **Driver check-in** — mobile shift start with pre-trip temperature and a photo, arrivals, and a
  proof-of-delivery signature stored content-addressed with its hash kept as evidence.
- **Role-based access control** — Dispatcher, Fleet Manager and Driver, driven from one permission
  table that every route is checked against (a route added without an entry fails the suite).
- **Samsara webhook ingest** — `POST /api/v1/webhooks/samsara`, HMAC-SHA256 signature required,
  duplicate `eventId` stored once, unknown vehicles quarantined rather than dropped, °C converted once.
- **Immutable 24-month audit record** — database triggers refuse `UPDATE`, `DELETE` and `TRUNCATE` on
  readings; hash chains per vehicle verify away from the server; the retention purge refuses to run
  inside the 24-month FSMA window. Proved against PostgreSQL 15, not only SQLite.
- **FSMA exports** — CSV and JSON that re-verify the hash chain on the way out and carry the
  acknowledgement notes.
- **Vehicle master import** — your spreadsheet imports cleanly, formula columns are ignored and
  reported, disagrees are kept for review instead of silently dropped.
- **Stack as requested** — Python 3.11+, FastAPI 0.165, SQLAlchemy 2, Alembic, pytest.

Gates measured on the delivered commit `e4695cc`, in a cold clone: build **pass** (`pip install -e
".[dev]"`, ruff clean, mypy clean across 43 source files, wheel built), tests **134 passed / 0
failed** (API, three Chromium browser tests, and the demo page test that reads the exported CSV back
row by row), coverage **93 % lines**, demo **HTTP 200** serving the bundle this commit builds.

## How to run it

From the repository root:

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
cp .env.example .env      # then set SAMSARA_WEBHOOK_SECRET and a real JWT_SECRET
uvicorn backend.app.main:app --reload
```

`GET /healthz` answers `{"status":"ok"}`, `GET /readyz` touches the database, interactive API docs are
at `/api/docs`. SQLite is the default so it starts with no services; set `DATABASE_URL` for
PostgreSQL 15. To create the first account:

```bash
python -m backend.app.cli create-user --email you@northstar.example --password '<a-real-password>' \
  --name "Your Name" --role fleet_manager
```

The screens are at `/ui` and the demo bundle can be played locally with
`python3 -m http.server 8080 --directory demo-site` (a `file://` open will not work — browsers block
ES modules that way).

## Environment variables

The full set with comments is `.env.example`. The ones that matter before go-live:

| Variable | Why |
|---|---|
| `DATABASE_URL` | PostgreSQL 15 in production (`postgresql+psycopg://…`); SQLite otherwise |
| `SAMSARA_WEBHOOK_SECRET` | HMAC secret for the Samsara webhook. **The webhook refuses every call while this is unset.** |
| `JWT_SECRET` | Signs the 15-minute access and 7-day refresh tokens. 32+ random bytes; unset means sessions end on every restart |
| `SMS_PROVIDER` + `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM_NUMBER` | Real alert texts. Defaults to `recording`, which keeps messages in memory |
| `ALERT_SMS_TO` | Comma-separated on-call dispatchers who also get the text |
| `BLOB_STORE` (+ `BLOB_BUCKET`, `AWS_*`) | `local` keeps photos and signatures on disk; `s3` puts them in a bucket (SigV4 is in-process, no AWS SDK needed) |
| `ALERT_THRESHOLD_F`, `EXCURSION_ALERT_MINUTES`, `RETENTION_MONTHS`, `STALE_GAP_SECONDS` | The rulebook: 38 °F, 10 minutes, 24 months, 2-minute gap pause |

`DEPLOY.md` is the runbook for your AWS account: ECS Fargate + RDS PostgreSQL in us-east-1, with the
migration, environment and health-check steps.

## Deliberately not included

Agreed as out of scope for this delivery — all listed in the design document before any code was
written: native mobile apps, route optimisation and ETA prediction, driver payroll, invoicing, an
offline-first driver app (the check-in form retries one failed submit, nothing more), multi-region
failover, SSO, Samsara *outbound* API calls (we receive webhooks only), and historical data migration
(you have none).

## Known limitations

`KNOWN-DEFECTS.md` at the repository root documents the rest: the container image was never built by a
daemon (there is none in our build environment) and no AWS deployment was made — the account and
credentials are yours; the fleet fixtures hold 8 representative vans rather than all 35; SMS runs
through the recording gateway until Twilio credentials are set; the demo's dispatcher board is a
desktop console, so it scrolls sideways on a phone while the driver view at `/ui` is built for one.
None of these is a code defect and none blocks day-one use.

## One round of changes, if you want them

Reply to the delivery email with your decision: **accept**, or **one change** you would like made.
The same two buttons are on your tracking page. If something is broken rather than different from
what you expected, say so and it is a bug, not a change request — either way, describe what you did
and what happened, and it gets fixed.
