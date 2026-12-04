"""The cold-chain rule as a pure function: no clock, no database, no network.

DESIGN §0.2/§0.3/§0.4 put the whole risk of this product in four sentences, so they live
in one small module that a property test can drive through any sequence of readings:

* above 38.0 °F for ten consecutive minutes is an ALERT; nine minutes is an EXCURSION;
* 38.0 °F itself is not an excursion (the comparison uses the unrounded value);
* a dip back to 37.9 stops the clock and starts it again from zero;
* a gap longer than two minutes pauses the clock rather than counting as cool air, and a
  vehicle that stops reporting becomes STALE — and then says so out loud.

`step()` is the only place those sentences are implemented. The service layer stores the
snapshot, appends the events and sends the SMS; it never re-decides the rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..ingest.units import celsius_to_fahrenheit, celsius_to_fahrenheit_raw

OK = "OK"
WATCH = "WATCH"
EXCURSION = "EXCURSION"
ALERT = "ALERT"
STALE = "STALE"

EXCURSION_STARTED = "excursion_started"
EXCURSION_CLEARED = "excursion_cleared"
ALERT_OPENED = "alert_opened"
NO_SIGNAL = "no_signal"
SIGNAL_RESTORED = "signal_restored"


def aware(value: datetime) -> datetime:
    """SQLite hands back naive datetimes; every instant in this product is UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@dataclass(frozen=True)
class ThresholdConfig:
    alert_f: float = 38.0
    watch_f: float = 37.0
    alert_after_minutes: int = 10
    stale_gap_seconds: int = 120
    no_signal_after_minutes: int = 10
    rise_readings: int = 3
    rise_delta_f: float = 0.5

    @property
    def alert_after_seconds(self) -> float:
        return float(self.alert_after_minutes) * 60.0


@dataclass(frozen=True)
class Reading:
    at: datetime
    temp_c: float

    @property
    def temp_f(self) -> float:
        """What the wireframe prints: rounded to 0.1 °F."""
        return celsius_to_fahrenheit(self.temp_c)

    @property
    def temp_f_exact(self) -> float:
        """What the rule compares: never rounded before the comparison."""
        return celsius_to_fahrenheit_raw(self.temp_c)


@dataclass(frozen=True)
class EngineEvent:
    kind: str
    at: datetime
    detail: dict[str, object] = field(default_factory=dict)


@dataclass
class VehicleSnapshot:
    state: str = OK
    last_at: datetime | None = None
    last_temp_f: float | None = None
    excursion_started_at: datetime | None = None
    excursion_seconds: float = 0.0
    peak_f: float | None = None
    alert_opened_at: datetime | None = None
    no_signal_at: datetime | None = None
    recent: list[float] = field(default_factory=list)

    @property
    def alert_open(self) -> bool:
        return self.alert_opened_at is not None

    @property
    def excursion_minutes(self) -> float:
        return round(self.excursion_seconds / 60.0, 2)


def _is_rising(snapshot: VehicleSnapshot, cfg: ThresholdConfig, current_f: float) -> bool:
    window = (snapshot.recent + [current_f])[-(cfg.rise_readings + 1) :]
    if len(window) < cfg.rise_readings or window[-1] - window[0] < cfg.rise_delta_f:
        return False
    return all(b >= a for a, b in zip(window, window[1:], strict=False))


def step(
    snapshot: VehicleSnapshot, reading: Reading, cfg: ThresholdConfig
) -> list[EngineEvent]:
    """Advance one vehicle by one reading. Mutates `snapshot`, returns what happened."""
    events: list[EngineEvent] = []
    at = aware(reading.at)
    gap = (at - aware(snapshot.last_at)).total_seconds() if snapshot.last_at else None
    paused = gap is not None and gap > cfg.stale_gap_seconds

    if snapshot.no_signal_at is not None:
        snapshot.no_signal_at = None
        events.append(EngineEvent(SIGNAL_RESTORED, at, {"gap_seconds": gap}))

    exact_f = reading.temp_f_exact
    if paused:
        # The clock paused: a van silent for four minutes has not been cold for four minutes.
        elapsed = 0.0
    else:
        elapsed = max(0.0, gap or 0.0)

    if exact_f > cfg.alert_f:
        if snapshot.excursion_started_at is None:
            snapshot.excursion_started_at = at
            snapshot.excursion_seconds = 0.0
            snapshot.peak_f = exact_f
            events.append(
                EngineEvent(
                    EXCURSION_STARTED,
                    at,
                    {"temp_f": reading.temp_f, "threshold_f": cfg.alert_f},
                )
            )
        else:
            snapshot.excursion_seconds += elapsed
            snapshot.peak_f = max(snapshot.peak_f or exact_f, exact_f)
        limit = cfg.alert_after_seconds
        if snapshot.alert_opened_at is None and snapshot.excursion_seconds >= limit:
            snapshot.alert_opened_at = at
            events.append(
                EngineEvent(
                    ALERT_OPENED,
                    at,
                    {
                        "temp_f": reading.temp_f,
                        "peak_f": round(snapshot.peak_f or exact_f, 1),
                        "excursion_minutes": snapshot.excursion_minutes,
                    },
                )
            )
        snapshot.state = ALERT if snapshot.alert_opened_at is not None else EXCURSION
    else:
        if snapshot.excursion_started_at is not None:
            events.append(
                EngineEvent(
                    EXCURSION_CLEARED,
                    at,
                    {
                        "temp_f": reading.temp_f,
                        "excursion_minutes": snapshot.excursion_minutes,
                        "alerted": snapshot.alert_opened_at is not None,
                    },
                )
            )
        snapshot.excursion_started_at = None
        snapshot.excursion_seconds = 0.0
        snapshot.alert_opened_at = None
        snapshot.peak_f = None
        snapshot.state = (
            WATCH if (exact_f >= cfg.watch_f or _is_rising(snapshot, cfg, reading.temp_f)) else OK
        )

    snapshot.recent = (snapshot.recent + [reading.temp_f])[-8:]
    snapshot.last_at = at
    snapshot.last_temp_f = reading.temp_f
    return events


def tick(snapshot: VehicleSnapshot, at: datetime, cfg: ThresholdConfig) -> list[EngineEvent]:
    """Advance a vehicle clock with no reading: the silent van must not look healthy."""
    events: list[EngineEvent] = []
    now = aware(at)
    if snapshot.last_at is None:
        return events
    silence = (now - aware(snapshot.last_at)).total_seconds()
    if silence <= cfg.stale_gap_seconds:
        return events
    snapshot.state = STALE
    if snapshot.no_signal_at is None and silence >= cfg.no_signal_after_minutes * 60:
        snapshot.no_signal_at = now
        events.append(
            EngineEvent(NO_SIGNAL, now, {"silent_seconds": round(silence, 1)})
        )
    return events
