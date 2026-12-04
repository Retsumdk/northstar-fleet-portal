"""Pydantic v2 request and response models."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GpsCoords(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    speedMph: float | None = Field(default=None, ge=0, le=200)


class SamsaraPayload(BaseModel):
    """The RFP's payload, §3. Unknown keys are refused rather than silently dropped."""

    model_config = ConfigDict(extra="forbid")

    eventId: str = Field(min_length=1, max_length=120)
    eventType: str = Field(default="ReeferTelemetryUpdated", max_length=80)
    vehicleId: str = Field(min_length=1, max_length=80)
    timestamp: datetime
    tempCelsius: float = Field(ge=-60, le=60)
    setPointCelsius: float | None = Field(default=None, ge=-60, le=60)
    gpsCoords: GpsCoords

    @field_validator("eventId", "vehicleId")
    @classmethod
    def _no_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value.strip()

    @field_validator("timestamp")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("timestamp must carry a timezone (the RFP sends Z)")
        return value


class WebhookAck(BaseModel):
    eventId: str
    status: str


class Health(BaseModel):
    status: str


class RejectedRow(BaseModel):
    row: int
    reason: str


class ImportReport(BaseModel):
    added: int
    updated: int
    unchanged: int
    rejected: list[RejectedRow]
    warnings: list[str]
    dry_run: bool



class AlertOut(BaseModel):
    """One alert as the dispatcher sees it - a fold over its own append-only events."""

    alert_key: str
    vehicle_id: str
    status: str
    state: str
    opened_at: datetime
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    temp_f: float | None = None
    minutes: float | None = None
    ack_note: str | None = None
    resolve_note: str | None = None


class AlertList(BaseModel):
    alerts: list[AlertOut]
    active: int


class NoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=3, max_length=1000)


class ResolveRequest(NoteRequest):
    force: bool = False


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh: str = Field(min_length=1, max_length=4096)


class TokenPairOut(BaseModel):
    access: str
    refresh: str
    role: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    id: int
    email: str
    name: str
    role: str
    phone: str | None = None
    sms_alerts: bool = False
    active: bool = True


class FleetRow(BaseModel):
    vehicle_id: str
    driver: str | None = None
    corridor: str | None = None
    temp_f: float | None = None
    state: str
    excursion_minutes: float = 0.0
    last_ts: datetime | None = None
    age_s: float | None = None
    lat: float | None = None
    lng: float | None = None


class FleetOut(BaseModel):
    generated_at: datetime
    count: int
    stale_after_s: int
    fleet: list[FleetRow]


class ReadingOut(BaseModel):
    event_id: str
    at: datetime
    received_at: datetime
    temp_c: float
    temp_f: float
    setpoint_c: float | None = None
    lat: float | None = None
    lng: float | None = None
    speed_mph: float | None = None


class TelemetryOut(BaseModel):
    vehicle_id: str
    count: int
    readings: list[ReadingOut]
