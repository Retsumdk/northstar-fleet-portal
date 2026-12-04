"""Temperature conversion. The wire is Celsius; the rulebook is Fahrenheit."""

from __future__ import annotations

FLEET_THRESHOLD_F = 38.0


def celsius_to_fahrenheit_raw(celsius: float) -> float:
    """The exact value the rule is compared against (never rounded before comparison)."""
    return celsius * 9.0 / 5.0 + 32.0


def celsius_to_fahrenheit(celsius: float) -> float:
    """Convert and round to 0.1 °F — the precision the wireframe prints."""
    return round(celsius * 9.0 / 5.0 + 32.0, 1)


def fahrenheit_to_celsius(fahrenheit: float) -> float:
    return round((fahrenheit - 32.0) * 5.0 / 9.0, 4)


def exceeds_threshold(temp_f_unrounded: float, threshold_f: float = FLEET_THRESHOLD_F) -> bool:
    """Compare the unrounded value: 38.04 °F is over 38 °F even though it prints 38.0."""
    return temp_f_unrounded > threshold_f
