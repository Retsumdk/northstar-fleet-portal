# Known limitations

What this delivery deliberately does not prove, and why. None of these is a defect in the running
application; they are the edges of what was built and tested. An independent review passed this
commit at 93/100 with no open severity-1 or severity-2 findings.

## The container image has never been built

`Dockerfile`, `docker-compose.yml` and `DEPLOY.md` (ECS Fargate + RDS PostgreSQL, us-east-1) are in the
repository and the wheel they install builds, but our build environment has no Docker daemon, so
`docker build` was never run here and no AWS deployment was made — the account and credentials are the
client's. What *was* verified: `pip install -e ".[postgres]"` in a clean venv installs psycopg 3 and
FastAPI, `backend.app.main` imports, and the image's own command
(`uvicorn backend.app.main:app --proxy-headers`) serves `GET /healthz`. So the install line and the
command are correct; the base image, layer caching and `HEALTHCHECK` are unproven until someone with a
daemon runs `docker build -t northstar-portal .` once.

## The fleet data is representative, not exhaustive

The fixtures carry eight vans (VAN-087 and its corridor neighbours) and one corridor summary. The
performance requirement — 35 vans answering inside 200 ms over 100,000 stored readings — is proved by a
generated fleet in `backend/tests/test_fleet.py`, not by importing 35 real vehicles. The client's own
master spreadsheet imports through the same path the test exercises.

## SMS sends through a recording gateway by default

`SMS_PROVIDER=recording` keeps alert texts in memory so the rule and the message shape can be tested
without spending money or leaking phone numbers. The Twilio REST call is implemented and asserted
against a mocked transport (`backend/tests/test_sms.py`); it has never been sent to a live Twilio
account. Set `SMS_PROVIDER=twilio` plus the three Twilio values to send for real.

## The demo is a simulation, and its board is a desktop console

The public demo at https://retsumdk.github.io/northstar-fleet-demo/ is a static bundle: no backend, no
live Samsara, no data leaving the browser. It plays the VAN-087 scenario from a recorded file through a
copy of the cold-chain rule that a test holds equal to the Python rule.

- The dispatcher board is a desktop console and is 522 px wide, so at a 390 px phone viewport the page
  scrolls sideways rather than the table scrolling inside its container. The *driver* view, which the
  brief asks to be mobile, is built and proved for a 390×844 viewport at `/ui`.
- The demo shows the dispatcher's screen only; the driver check-in flow is in the product, not in the
  demo.
- The exported file is named `VAN-087-cold-chain-record.csv` but carries the ambient vans' events from
  the same scenario as well, so a record named for one van can contain another van's excursion. The
  per-row state is correct (each row carries the state that reading produced).

## Not included, by agreement

Native mobile apps, route optimisation and ETA, driver payroll, invoicing, an offline-first driver app
(the check-in form retries one failed submit and nothing more), multi-region failover, SSO, outbound
Samsara API calls (the portal receives webhooks only), and historical data migration (there is none).
These were listed as out of scope in the design document before any code was written.

## How to report a problem

Reply to the delivery email with what you did and what happened. A behaviour that is broken is a
defect and is fixed; a behaviour that differs from what you expected is a change request, and the
delivery includes one round of those.
