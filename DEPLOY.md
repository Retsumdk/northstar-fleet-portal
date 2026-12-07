# Deploying the portal

The client's target is AWS `us-east-1` with PostgreSQL behind it. This guide takes the repository
to a running service there. **Provisioning the client's AWS account is not part of this delivery**
— no credentials for it exist here — so every step below is something their platform engineer runs
against an account they already control.

Three shapes work; pick one.

| Shape | Use it when | What it needs |
|---|---|---|
| `docker compose up` (repo root) | a demo, a staging box, or a single small host | Docker, two secrets in `.env` |
| ECS Fargate + RDS (§2) | the production target | an ECR image, an RDS instance, a task definition |
| a plain host + `uvicorn` | a pilot on one VM | Python 3.11+, PostgreSQL |

---

## 1. What the service needs

| Variable | Required | What it does |
|---|---|---|
| `DATABASE_URL` | yes in production | `postgresql+psycopg://user:pass@host:5432/northstar` |
| `SAMSARA_WEBHOOK_SECRET` | yes | HMAC-SHA256 key for `POST /api/v1/webhooks/samsara`; with it unset the route answers `503` |
| `JWT_SECRET` | strongly | signs access (15 min) and refresh (7 day) tokens; unset, each process mints its own and sessions end on restart |
| `SMS_PROVIDER` | no (`recording`) | `twilio` sends for real; `recording` keeps messages in memory |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM_NUMBER` | with `twilio` | the client's Twilio account |
| `ALERT_SMS_TO` | no | extra on-call dispatcher numbers, comma separated |
| `BLOB_STORE` | no (`local`) | `s3` puts pre-trip photos, POD photos and signatures in a bucket |
| `BLOB_BUCKET` / `BLOB_PREFIX` / `AWS_REGION` | with `s3` | where those blobs live |
| `RETENTION_MONTHS` | no (`24`) | the floor a purge may not cross |
| `ARCHIVE_DIR`, `BLOB_DIR` | no | writable paths; both are mounted at `/data` in the image |
| `ALERT_THRESHOLD_F`, `WATCH_F`, `EXCURSION_ALERT_MINUTES`, `STALE_GAP_SECONDS`, `STALE_ALERT_MINUTES` | no | the cold-chain rulebook; defaults are the brief's numbers and should stay |

`SMS_PROVIDER=recording` is a safe pilot mode: alerts are still opened, acknowledged and recorded,
and the message that *would* have been sent is kept — useful while the Twilio number is being
provisioned. Nothing else changes.

The whole list, with the defaults, is in `.env.example`.

---

## 2. ECS Fargate + RDS (the production shape)

1. **Database.** RDS PostgreSQL 15, `us-east-1`, a private subnet, encryption at rest on. Create
   the `northstar` database and a role that owns it. The app creates its tables and installs the
   append-only triggers on first start, so there is no separate migration step — but that also
   means the **first** task to boot is the one that creates the schema; start with one task and
   scale out after it is healthy.
2. **Image.**
   ```bash
   aws ecr create-repository --repository-name northstar-fleet --region us-east-1
   docker build -t northstar-fleet .
   docker tag northstar-fleet:latest <account>.dkr.ecr.us-east-1.amazonaws.com/northstar-fleet:latest
   aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin <account>.dkr.ecr.us-east-1.amazonaws.com
   docker push <account>.dkr.ecr.us-east-1.amazonaws.com/northstar-fleet:latest
   ```
3. **Secrets.** Put `SAMSARA_WEBHOOK_SECRET`, `JWT_SECRET` (and the Twilio values when they arrive)
   in AWS Secrets Manager and reference them from the task definition's `secrets` block — not in
   the image, not in a plain environment variable.
4. **Task definition.** One container, port 8000, the table in §1 as `environment`, the container's
   health check already points at `/healthz`. Give the task role `s3:PutObject`/`s3:GetObject` on
   the blob bucket when `BLOB_STORE=s3`.
5. **Service.** Fargate, behind an ALB with an HTTPS listener, desired count 2 after the first task
   is healthy. The image runs uvicorn with `--proxy-headers`, so the client's real address and
   scheme reach the app.
6. **Samsara.** Point the webhook at `https://<host>/api/v1/webhooks/samsara`, with the same secret
   you stored in step 3. Samsara sends `X-Samsara-Signature` and `X-Samsara-Timestamp`; a wrong
   signature is `401` and a timestamp older than five minutes is `401` (replay).
7. **First account.** Create the first fleet manager, then let them create the rest in the app:
   ```bash
   python -m backend.app.cli create-user --email dispatcher@northstar.example \
     --password '<a long one>' --name 'Dana Whitfield' --role fleet_manager
   ```

### Sizing, honestly

35 vans at one reading per 30 s is about 100,800 rows a day, roughly 74 million rows over the
24-month retention window. A `db.t4g.medium` answers the fleet board and the export queries comfortably —
the readings table is indexed on the vehicle and on the device timestamp, and the fleet endpoint is
capped at `MAX_FLEET_TELEMETRY_ROWS` rows per vehicle. Re-measure before choosing instance size for a larger
fleet.

---

## 3. A single host, if that is all they want

```bash
sudo apt install -y python3.11 python3.11-venv postgresql-15
python3.11 -m venv /opt/northstar && . /opt/northstar/bin/activate
pip install '.[postgres]'
cp .env.example .env      # then set DATABASE_URL, the two secrets, and BLOB_DIR/ARCHIVE_DIR
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --proxy-headers
```

Put nginx or Caddy in front for TLS. Take `pg_dump` backups on a schedule: it is the record, and the
append-only triggers protect it from the application, not from a disk failure.

---

## 4. After it is up

- `GET /healthz` → `{"status":"ok"}`; `GET /readyz` touches the database.
- Sign in at `/ui` as the fleet manager and import the vehicle master under **FSMA reports**.
- `GET /api/v1/audit/verify` recomputes each table's hash chain; run it after the first day of
  traffic, and keep the answer — it is the evidence that the record was not edited.
- The public demo (`demo-site/`) is the same screens with a simulated feed and no server; it is
  published separately and needs no deployment.

## 5. What this repository does not do

- It does not provision the AWS account, the VPC, the certificates or the DNS record.
- It does not configure PCI/backup policies for the client's RDS instance.
- It does not ship a native mobile app; the driver flow is a mobile web page.
- It does not call Samsara outbound — telemetry arrives by webhook only.
