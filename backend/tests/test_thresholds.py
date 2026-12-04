"""The cold-chain rule, driven only through `step()`/`tick()` — no clock, database or web.

Each test is one sentence from DESIGN §0.2/§0.3/§0.4 turned into a reading sequence.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.app.engine import thresholds as engine
from backend.app.ingest.units import fahrenheit_to_celsius

CFG = engine.ThresholdConfig()
T0 = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
WARM_C = 5.0  # 41.0 °F
COOL_C = fahrenheit_to_celsius(35.0)


def readings(
    start: datetime, minutes: float, temp_c: float, step: int = 30
) -> list[engine.Reading]:
    count = int(minutes * 60 / step)
    return [
        engine.Reading(at=start + timedelta(seconds=step * index), temp_c=temp_c)
        for index in range(count + 1)
    ]


def run(
    sequence: list[engine.Reading], cfg: engine.ThresholdConfig = CFG
) -> tuple[engine.VehicleSnapshot, list[engine.EngineEvent]]:
    snapshot = engine.VehicleSnapshot()
    events: list[engine.EngineEvent] = []
    for reading in sequence:
        events.extend(engine.step(snapshot, reading, cfg))
    return snapshot, events


def kinds(events: list[engine.EngineEvent]) -> list[str]:
    return [event.kind for event in events]


def test_nine_minutes_at_41f_is_an_excursion_and_nothing_more() -> None:
    snapshot, events = run(readings(T0, 9, WARM_C))
    assert snapshot.state == engine.EXCURSION
    assert engine.ALERT_OPENED not in kinds(events)
    assert snapshot.alert_opened_at is None
    assert snapshot.excursion_minutes == pytest.approx(9.0)


def test_ten_minutes_opens_exactly_one_alert() -> None:
    snapshot, events = run(readings(T0, 10, WARM_C))
    assert snapshot.state == engine.ALERT
    assert kinds(events).count(engine.ALERT_OPENED) == 1
    opened = next(event for event in events if event.kind == engine.ALERT_OPENED)
    assert opened.detail["excursion_minutes"] == pytest.approx(10.0)
    assert opened.detail["peak_f"] == 41.0


def test_twenty_more_minutes_do_not_open_the_alert_again() -> None:
    snapshot, events = run(readings(T0, 20, WARM_C))
    assert snapshot.state == engine.ALERT
    assert kinds(events).count(engine.ALERT_OPENED) == 1
    assert snapshot.excursion_minutes == pytest.approx(20.0)


def test_38_0_fahrenheit_is_not_an_excursion() -> None:
    snapshot, events = run(readings(T0, 15, fahrenheit_to_celsius(38.0)))
    assert snapshot.state != engine.EXCURSION
    assert snapshot.state != engine.ALERT
    assert engine.ALERT_OPENED not in kinds(events)


def test_38_1_fahrenheit_alerts_after_ten_minutes() -> None:
    snapshot, events = run(readings(T0, 10, fahrenheit_to_celsius(38.1)))
    assert snapshot.state == engine.ALERT
    assert kinds(events).count(engine.ALERT_OPENED) == 1


def test_a_dip_to_37_9_resets_the_clock_to_zero() -> None:
    sequence = (
        readings(T0, 9, WARM_C)
        + [engine.Reading(at=T0 + timedelta(seconds=570), temp_c=fahrenheit_to_celsius(37.9))]
        + readings(T0 + timedelta(seconds=600), 9, WARM_C)
    )
    snapshot, events = run(sequence)
    assert snapshot.state == engine.EXCURSION
    assert kinds(events).count(engine.EXCURSION_CLEARED) == 1
    assert engine.ALERT_OPENED not in kinds(events)
    assert snapshot.excursion_minutes == pytest.approx(9.0)


def test_a_three_minute_gap_pauses_the_clock_instead_of_counting_as_cold_air() -> None:
    sequence = readings(T0, 9, WARM_C) + readings(T0 + timedelta(seconds=720), 1, WARM_C)
    snapshot, events = run(sequence)
    # 9 minutes of readings, a 3-minute silence, then one more minute: 10 minutes of *known*
    # warmth, not 13 — the van was not observed for three of them.
    assert snapshot.excursion_minutes == pytest.approx(9.0 + 1.0)
    assert engine.ALERT_OPENED in kinds(events)


def test_a_gap_right_after_nine_minutes_still_holds_the_alert_back() -> None:
    sequence = readings(T0, 9, WARM_C) + readings(T0 + timedelta(seconds=900), 0, WARM_C)
    snapshot, events = run(sequence)
    assert snapshot.state == engine.EXCURSION
    assert engine.ALERT_OPENED not in kinds(events)


def test_returning_to_range_clears_the_excursion() -> None:
    sequence = readings(T0, 4, WARM_C) + readings(T0 + timedelta(seconds=240), 2, COOL_C)
    snapshot, events = run(sequence)
    assert snapshot.state in {engine.OK, engine.WATCH}
    assert kinds(events).count(engine.EXCURSION_CLEARED) == 1
    assert snapshot.excursion_seconds == 0.0


def test_a_second_excursion_after_a_clear_opens_a_second_alert() -> None:
    sequence = (
        readings(T0, 10, WARM_C)
        + readings(T0 + timedelta(seconds=600), 2, COOL_C)
        + readings(T0 + timedelta(seconds=720), 10, WARM_C)
    )
    snapshot, events = run(sequence)
    assert kinds(events).count(engine.ALERT_OPENED) == 2


def test_a_rising_trend_is_watch_even_below_the_watch_band() -> None:
    temps = [fahrenheit_to_celsius(value) for value in (36.2, 36.5, 36.8)]
    snapshot, _ = run(
        [engine.Reading(at=T0 + timedelta(seconds=30 * i), temp_c=value)
         for i, value in enumerate(temps)]
    )
    assert snapshot.last_temp_f == pytest.approx(36.8)
    assert snapshot.state == engine.WATCH


def test_a_flat_cool_van_is_ok() -> None:
    snapshot, _ = run(readings(T0, 3, fahrenheit_to_celsius(36.0)))
    assert snapshot.state == engine.OK


def test_a_silent_van_goes_stale_and_says_so_once() -> None:
    snapshot = engine.VehicleSnapshot()
    engine.step(snapshot, engine.Reading(at=T0, temp_c=COOL_C), CFG)
    assert engine.tick(snapshot, T0 + timedelta(minutes=3), CFG) == []
    assert snapshot.state == engine.STALE
    assert snapshot.no_signal_at is None
    first = engine.tick(snapshot, T0 + timedelta(minutes=11), CFG)
    assert [event.kind for event in first] == [engine.NO_SIGNAL]
    assert snapshot.state == engine.STALE
    assert engine.tick(snapshot, T0 + timedelta(minutes=20), CFG) == []


def test_a_reading_after_a_silence_restores_the_signal() -> None:
    snapshot = engine.VehicleSnapshot()
    engine.step(snapshot, engine.Reading(at=T0, temp_c=COOL_C), CFG)
    engine.tick(snapshot, T0 + timedelta(minutes=11), CFG)
    back = engine.Reading(at=T0 + timedelta(minutes=12), temp_c=COOL_C)
    events = engine.step(snapshot, back, CFG)
    assert engine.SIGNAL_RESTORED in [event.kind for event in events]
    assert snapshot.no_signal_at is None


def test_the_knobs_are_configuration_not_constants() -> None:
    strict = engine.ThresholdConfig(alert_after_minutes=5)
    snapshot, events = run(readings(T0, 5, WARM_C), cfg=strict)
    assert snapshot.state == engine.ALERT
    assert engine.ALERT_OPENED in kinds(events)
