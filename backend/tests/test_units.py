"""The conversion and the threshold comparison, which the alert rule will stand on."""

from __future__ import annotations

import pytest

from backend.app.ingest.units import (
    celsius_to_fahrenheit,
    celsius_to_fahrenheit_raw,
    exceeds_threshold,
    fahrenheit_to_celsius,
)


@pytest.mark.parametrize(
    ("celsius", "fahrenheit"),
    [(5.0, 41.0), (2.2, 36.0), (3.3333, 38.0), (-18.0, -0.4), (0.0, 32.0)],
)
def test_celsius_to_fahrenheit_rounds_to_a_tenth(celsius: float, fahrenheit: float) -> None:
    assert celsius_to_fahrenheit(celsius) == fahrenheit


def test_the_rfp_sample_reading_is_41_degrees() -> None:
    assert celsius_to_fahrenheit(5.0) == 41.0


def test_threshold_compares_the_unrounded_value() -> None:
    reading = celsius_to_fahrenheit_raw(3.36)  # 38.048 °F
    assert celsius_to_fahrenheit(3.36) == 38.0
    assert exceeds_threshold(reading) is True, "38.048 prints as 38.0 but is over the limit"


def test_38_0_exactly_is_not_an_excursion() -> None:
    assert exceeds_threshold(celsius_to_fahrenheit_raw(fahrenheit_to_celsius(38.0))) is False


def test_fahrenheit_to_celsius_round_trip() -> None:
    assert celsius_to_fahrenheit(fahrenheit_to_celsius(38.0)) == 38.0
