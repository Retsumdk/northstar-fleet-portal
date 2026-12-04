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
    admin_bootstrap_token: str | None = None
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
    display_timezone: str = "America/New_York"
    max_webhook_bytes: int = 64 * 1024
    replay_window_seconds: int = 300
    future_skew_seconds: int = 300
    require_admin_for_alerts: bool = True

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            samsara_webhook_secret=os.getenv("SAMSARA_WEBHOOK_SECRET") or None,
            admin_bootstrap_token=os.getenv("ADMIN_BOOTSTRAP_TOKEN") or None,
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
            require_admin_for_alerts=_bool("REQUIRE_ADMIN_FOR_ALERTS", True),
        )
