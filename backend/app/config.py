"""Runtime configuration. One frozen object, read from the environment once per process."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return default if raw is None or not raw.strip() else int(raw)


def _list(name: str) -> tuple[str, ...]:
    raw = os.getenv(name) or ""
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return default if raw is None or not raw.strip() else float(raw)


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite+pysqlite:///./northstar.db"
    samsara_webhook_secret: str | None = None
    jwt_secret: str | None = None
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    alert_threshold_f: float = 38.0
    watch_f: float = 37.0
    excursion_alert_minutes: int = 10
    stale_gap_seconds: int = 120
    stale_alert_minutes: int = 10
    sms_provider: str = "recording"
    alert_sms_to: tuple[str, ...] = ()
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_from_number: str | None = None
    retention_months: int = 24
    archive_dir: str = "./archive"
    display_timezone: str = "America/New_York"
    max_webhook_bytes: int = 64 * 1024
    replay_window_seconds: int = 300
    future_skew_seconds: int = 300
    max_fleet_telemetry_rows: int = 1000
    blob_store: str = "local"
    blob_dir: str = "./blobs"
    blob_bucket: str | None = None
    blob_prefix: str = "northstar"
    aws_region: str = "us-east-1"
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    s3_endpoint: str | None = None
    max_photo_bytes: int = 5 * 1024 * 1024
    max_signature_bytes: int = 200 * 1024
    pretrip_temp_min_f: float = -40.0
    pretrip_temp_max_f: float = 60.0

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            samsara_webhook_secret=os.getenv("SAMSARA_WEBHOOK_SECRET") or None,
            jwt_secret=os.getenv("JWT_SECRET") or None,
            access_token_minutes=_int("ACCESS_TOKEN_MINUTES", 15),
            refresh_token_days=_int("REFRESH_TOKEN_DAYS", 7),
            login_max_failures=_int("LOGIN_MAX_FAILURES", 5),
            login_lockout_minutes=_int("LOGIN_LOCKOUT_MINUTES", 15),
            alert_threshold_f=_float("ALERT_THRESHOLD_F", 38.0),
            watch_f=_float("WATCH_F", 37.0),
            excursion_alert_minutes=_int("EXCURSION_ALERT_MINUTES", 10),
            stale_gap_seconds=_int("STALE_GAP_SECONDS", 120),
            stale_alert_minutes=_int("STALE_ALERT_MINUTES", 10),
            sms_provider=(os.getenv("SMS_PROVIDER", "recording").strip().lower() or "recording"),
            alert_sms_to=_list("ALERT_SMS_TO"),
            twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID") or None,
            twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN") or None,
            twilio_from_number=os.getenv("TWILIO_FROM_NUMBER") or None,
            retention_months=_int("RETENTION_MONTHS", 24),
            archive_dir=os.getenv("ARCHIVE_DIR", cls.archive_dir),
            max_fleet_telemetry_rows=_int("MAX_FLEET_TELEMETRY_ROWS", 1000),
            blob_store=(os.getenv("BLOB_STORE", "local").strip().lower() or "local"),
            blob_dir=os.getenv("BLOB_DIR", "./blobs"),
            blob_bucket=os.getenv("BLOB_BUCKET") or None,
            blob_prefix=os.getenv("BLOB_PREFIX", "northstar"),
            aws_region=os.getenv("AWS_REGION", "us-east-1"),
            aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID") or None,
            aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY") or None,
            s3_endpoint=os.getenv("S3_ENDPOINT") or None,
            max_photo_bytes=_int("MAX_PHOTO_BYTES", 5 * 1024 * 1024),
            max_signature_bytes=_int("MAX_SIGNATURE_BYTES", 200 * 1024),
            pretrip_temp_min_f=_float("PRETRIP_TEMP_MIN_F", -40.0),
            pretrip_temp_max_f=_float("PRETRIP_TEMP_MAX_F", 60.0),
        )
