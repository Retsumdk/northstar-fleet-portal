"""M7's first half: the browser copy of the cold-chain rule must agree with the server's.

The public demo is static, so it cannot call the FastAPI service. It carries its own copy of
the rule (`demo-site/engine.js`), and a copy that drifts is worse than no demo at all: the page
would show a van going red at a moment the product would not. So the copy is not trusted —
it is driven through the same readings as `backend/app/engine/thresholds.py` and the two are
compared step by step, on the recorded VAN-087 scenario and on seeded random sequences that
include dips, gaps and the exact 38.0 °F boundary.

The bundle itself is checked too: a static demo that quietly fetches the network, or carries a
stray absolute asset path, breaks the moment Pages serves it under `/<repo>/`.
"""

from __future__ import annotations

import json
import random
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from backend.app.engine import thresholds as engine
from backend.app.ingest.units import fahrenheit_to_celsius

REPO = Path(__file__).resolve().parents[2]
DEMO = REPO / "demo-site"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    NODE is None, reason="node is needed to run the browser copy of the rule"
)


def _js_results(scenarios: list[dict[str, Any]], tmp_path: Path) -> list[dict[str, Any]]:
    """Run every scenario through demo-site/engine.js and read back what it decided."""
    runner = tmp_path / "run-engine.mjs"
    runner.write_text(
        f"""
import {{ snapshot, step, tick, DEFAULT_CONFIG }} from {json.dumps((DEMO / "engine.js").as_uri())};

const scenarios = JSON.parse(process.argv[2]);
const out = scenarios.map((scenario) => {{
  const state = snapshot();
  const trace = [];
  for (const reading of scenario.readings) {{
    const events = reading.silent
      ? tick(state, reading.at, DEFAULT_CONFIG)
      : step(state, {{ at: reading.at, tempC: reading.c }}, DEFAULT_CONFIG);
    trace.push({{
      state: state.state,
      seconds: state.excursionSeconds,
      peak: state.peakF,
      alertOpen: state.alertOpenedAt !== null,
      events: events.map((event) => event.kind),
    }});
  }}
  return trace;
}});
process.stdout.write(JSON.stringify(out));
""",
        encoding="utf-8",
    )
    import subprocess

    completed = subprocess.run(
        [NODE, "--no-warnings", str(runner), json.dumps(scenarios)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _py_results(scenarios: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The same scenarios through the shipped Python engine."""
    out: list[list[dict[str, Any]]] = []
    for scenario in scenarios:
        state = engine.VehicleSnapshot()
        trace: list[dict[str, Any]] = []
        for reading in scenario["readings"]:
            at = datetime.fromtimestamp(reading["at"] / 1000, tz=UTC)
            if reading.get("silent"):
                events = engine.tick(state, at, engine.ThresholdConfig())
            else:
                events = engine.step(
                    state, engine.Reading(at=at, temp_c=reading["c"]), engine.ThresholdConfig()
                )
            trace.append(
                {
                    "state": state.state,
                    "seconds": state.excursion_seconds,
                    "peak": state.peak_f,
                    "alertOpen": state.alert_opened_at is not None,
                    "events": [event.kind for event in events],
                }
            )
        out.append(trace)
    return out


def _compare(scenarios: list[dict[str, Any]], tmp_path: Path) -> None:
    browser = _js_results(scenarios, tmp_path)
    server = _py_results(scenarios)
    assert len(browser) == len(server)
    for index, (js_trace, py_trace) in enumerate(zip(browser, server, strict=True)):
        assert len(js_trace) == len(py_trace), f"scenario {index}: different number of steps"
        for step_index, (js_step, py_step) in enumerate(zip(js_trace, py_trace, strict=True)):
            where = f"scenario {index} step {step_index}"
            assert js_step["state"] == py_step["state"], (
                f"{where}: {js_step['state']} vs {py_step['state']}"
            )
            assert js_step["events"] == py_step["events"], (
                f"{where}: {js_step['events']} vs {py_step['events']}"
            )
            assert js_step["alertOpen"] == py_step["alertOpen"], where
            assert js_step["seconds"] == pytest.approx(py_step["seconds"], abs=1e-6), where
            if py_step["peak"] is None:
                assert js_step["peak"] is None, where
            else:
                assert js_step["peak"] == pytest.approx(py_step["peak"], abs=1e-9), where


def _van_087() -> dict[str, Any]:
    scenario = json.loads((DEMO / "van-087-scenario.json").read_text(encoding="utf-8"))
    start = int(datetime.fromisoformat(scenario["start"].replace("Z", "+00:00")).timestamp() * 1000)
    return {
        "readings": [
            {"at": start + index * 30_000, "c": reading["c"]}
            for index, reading in enumerate(scenario["readings"])
        ]
    }


def _random_scenario(seed: int) -> dict[str, Any]:
    """Readings every 30 s at a temperature that wanders, with a dip and a two-minute-plus gap."""
    rng = random.Random(seed)
    at = int(datetime(2026, 12, 7, 9, 0, tzinfo=UTC).timestamp() * 1000)
    readings: list[dict[str, Any]] = []
    temp_f = 34.0
    count = 60
    for index in range(count):
        if index == 15:
            temp_f = 39.5
        if index == 22:
            temp_f = 33.0
        if index == 30:
            temp_f = 41.0
        if index == 45:
            temp_f = 38.0
        temp_f = max(28.0, min(45.0, temp_f + rng.choice([-0.6, -0.2, 0.0, 0.2, 0.4, 1.2])))
        gap_ms = 30_000
        if index == 34:
            gap_ms = 15 * 60_000  # a van that stops reporting for fifteen minutes
        at += gap_ms
        readings.append({"at": at, "c": fahrenheit_to_celsius(round(temp_f, 1))})
        if index == 35:
            readings.append({"at": at + 60_000, "silent": True})
            at += 60_000
        if index == 40:
            for extra in range(1, 4):
                readings.append({"at": at + extra * 60_000, "silent": True})
            at += 4 * 60_000
    assert len(readings) > count
    return {"readings": readings}


def test_the_recorded_van_087_scenario_plays_the_same_in_the_browser(tmp_path: Path) -> None:
    _compare([_van_087()], tmp_path)


def test_random_sequences_agree_step_for_step(tmp_path: Path) -> None:
    _compare([_random_scenario(seed) for seed in (1, 2, 3, 7, 11)], tmp_path)


def test_every_state_the_page_can_draw_is_reached_by_the_scenario(tmp_path: Path) -> None:
    """A demo that never shows WATCH or the alert opening would prove nothing on screen."""
    trace = _js_results([_van_087()], tmp_path)[0]
    states = {entry["state"] for entry in trace}
    assert {"OK", "EXCURSION", "ALERT"} <= states
    kinds = [kind for entry in trace for kind in entry["events"]]
    assert kinds.count("alert_opened") == 1
    assert kinds.index("excursion_started") < kinds.index("alert_opened")


def test_the_bundle_is_static_and_self_contained() -> None:
    index = (DEMO / "index.html").read_text(encoding="utf-8")
    app = (DEMO / "app.js").read_text(encoding="utf-8")
    assert (DEMO / "engine.js").is_file()
    assert (DEMO / "styles.css").is_file()
    assert "simulated telemetry, data stays in this browser" in index
    assert "app.js" in index and "styles.css" in index
    assert 'from "./engine.js"' in app
    engine_source = (DEMO / "engine.js").read_text(encoding="utf-8")
    for token in ("require(", "process.", "Buffer", "module.exports", "__dirname"):
        assert token not in engine_source, f"engine.js reaches for a Node-only global: {token}"
    for text, name in ((index, "index.html"), (app, "app.js")):
        assert '<script src="http' not in text, name
        assert 'fetch("http' not in text, name
        assert "fetch('http" not in text, name
        assert "XMLHttpRequest" not in text, name
    # Attribution is checked where it matters — `JOB/bin/brand-guard.sh` scans the staged diff and
    # the staged demo before it is published, so the strings are not repeated in this repo.


def test_the_export_is_a_csv_a_person_can_open() -> None:
    """The demo's export must be a real CSV: a header, then one row per reading."""
    app = (DEMO / "app.js").read_text(encoding="utf-8")
    assert "recorded_at_utc" in app and "temp_f" in app
    assert "text/csv" in app
    assert "VAN-087-cold-chain-record.csv" in app
