// The cold-chain rule in the browser: a line-for-line port of backend/app/engine/thresholds.py.
//
// The page has no server, so this file is the only thing that decides OK / WATCH / EXCURSION /
// ALERT / STALE in the demo. It is therefore not trusted on its own word: backend/tests/
// test_demo_engine.py drives this file and the Python engine through the same reading
// sequences (the VAN-087 scenario plus a thousand seeded random ones) and fails if the two
// disagree on state, excursions, alerts or the seconds on the clock.
//
// Times are epoch milliseconds here and aware datetimes in Python; every other field keeps the
// Python name so the two can be compared without a translation table.

export const OK = "OK";
export const WATCH = "WATCH";
export const EXCURSION = "EXCURSION";
export const ALERT = "ALERT";
export const STALE = "STALE";

export const EXCURSION_STARTED = "excursion_started";
export const EXCURSION_CLEARED = "excursion_cleared";
export const ALERT_OPENED = "alert_opened";
export const NO_SIGNAL = "no_signal";
export const SIGNAL_RESTORED = "signal_restored";

export const DEFAULT_CONFIG = Object.freeze({
  alertF: 38.0,
  watchF: 37.0,
  alertAfterMinutes: 10,
  staleGapSeconds: 120,
  noSignalAfterMinutes: 10,
  riseReadings: 3,
  riseDeltaF: 0.5,
});

export function fahrenheitRaw(celsius) {
  return (celsius * 9.0) / 5.0 + 32.0;
}

export function fahrenheit(celsius) {
  return Math.round(((celsius * 9.0) / 5.0 + 32.0) * 10) / 10;
}

export function snapshot() {
  return {
    state: OK,
    lastAt: null,
    lastTempF: null,
    excursionStartedAt: null,
    excursionSeconds: 0.0,
    peakF: null,
    alertOpenedAt: null,
    noSignalAt: null,
    recent: [],
  };
}

export function excursionMinutes(state) {
  return Math.round((state.excursionSeconds / 60.0) * 100) / 100;
}

function isRising(state, cfg, currentF) {
  const window = state.recent.concat([currentF]).slice(-(cfg.riseReadings + 1));
  if (window.length < cfg.riseReadings) return false;
  if (window[window.length - 1] - window[0] < cfg.riseDeltaF) return false;
  for (let i = 1; i < window.length; i += 1) {
    if (!(window[i] >= window[i - 1])) return false;
  }
  return true;
}

// Advance one vehicle by one reading. Mutates `state`, returns the events it produced.
export function step(state, reading, cfg = DEFAULT_CONFIG) {
  const events = [];
  const at = reading.at;
  const gap = state.lastAt === null ? null : (at - state.lastAt) / 1000.0;
  const paused = gap !== null && gap > cfg.staleGapSeconds;

  if (state.noSignalAt !== null) {
    state.noSignalAt = null;
    events.push({ kind: SIGNAL_RESTORED, at, detail: { gap_seconds: gap } });
  }

  const exactF = fahrenheitRaw(reading.tempC);
  const elapsed = paused ? 0.0 : Math.max(0.0, gap || 0.0);

  if (exactF > cfg.alertF) {
    if (state.excursionStartedAt === null) {
      state.excursionStartedAt = at;
      state.excursionSeconds = 0.0;
      state.peakF = exactF;
      events.push({
        kind: EXCURSION_STARTED,
        at,
        detail: { temp_f: fahrenheit(reading.tempC), threshold_f: cfg.alertF },
      });
    } else {
      state.excursionSeconds += elapsed;
      state.peakF = Math.max(state.peakF === null ? exactF : state.peakF, exactF);
    }
    const limit = cfg.alertAfterMinutes * 60.0;
    if (state.alertOpenedAt === null && state.excursionSeconds >= limit) {
      state.alertOpenedAt = at;
      events.push({
        kind: ALERT_OPENED,
        at,
        detail: {
          temp_f: fahrenheit(reading.tempC),
          peak_f: Math.round((state.peakF === null ? exactF : state.peakF) * 10) / 10,
          excursion_minutes: excursionMinutes(state),
        },
      });
    }
    state.state = state.alertOpenedAt !== null ? ALERT : EXCURSION;
  } else {
    if (state.excursionStartedAt !== null) {
      events.push({
        kind: EXCURSION_CLEARED,
        at,
        detail: {
          temp_f: fahrenheit(reading.tempC),
          excursion_minutes: excursionMinutes(state),
          alerted: state.alertOpenedAt !== null,
        },
      });
    }
    state.excursionStartedAt = null;
    state.excursionSeconds = 0.0;
    state.alertOpenedAt = null;
    state.peakF = null;
    state.state =
      exactF >= cfg.watchF || isRising(state, cfg, fahrenheit(reading.tempC)) ? WATCH : OK;
  }

  state.recent = state.recent.concat([fahrenheit(reading.tempC)]).slice(-8);
  state.lastAt = at;
  state.lastTempF = fahrenheit(reading.tempC);
  return events;
}

// Advance a vehicle clock with no reading: the silent van must not look healthy.
export function tick(state, at, cfg = DEFAULT_CONFIG) {
  const events = [];
  if (state.lastAt === null) return events;
  const silence = (at - state.lastAt) / 1000.0;
  if (silence <= cfg.staleGapSeconds) return events;
  state.state = STALE;
  if (state.noSignalAt === null && silence >= cfg.noSignalAfterMinutes * 60) {
    state.noSignalAt = at;
    events.push({ kind: NO_SIGNAL, at, detail: { silent_seconds: Math.round(silence * 10) / 10 } });
  }
  return events;
}
