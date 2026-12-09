/* The demo's whole behaviour. It reads one scenario file and plays it through the browser copy
   of the cold-chain rule (engine.js), so what a visitor sees is the product's decision, not a
   scripted highlight reel: the alert opens where the rule opens it.

   Nothing here talks to a network. The scenario, the rule, the readings and the acknowledgement
   all live in this browser tab, which is what "static demo" means and what the page says out loud. */

import { ALERT, DEFAULT_CONFIG, EXCURSION, WATCH, snapshot, step, tick } from "./engine.js";

const READINGS_MS = 30_000;
const TICK_MS = 900; // 30 s of the van's day per tick, so ten minutes takes nine seconds

const el = (id) => document.getElementById(id);
const banner = el("banner");
const playButton = el("play");
const stepButton = el("step");
const resetButton = el("reset");
const exportButton = el("export");
const clock = el("clock");
const indexLabel = el("index");
const fleetBody = document.querySelector("#fleet tbody");
const fleetText = el("fleet-text");
const feed = el("feed");
const feedEmpty = el("feed-empty");
const dialog = el("ack-dialog");
const form = el("ack-form");
const ackFor = el("ack-for");
const ackNote = el("ack-note");
const ackError = el("ack-error");

const STATE_WORDS = {
  OK: "in range",
  WATCH: "watching",
  EXCURSION: "above 38 °F, clock running",
  ALERT: "alert raised",
  STALE: "not reporting",
};

/* The other vans keep the board honest: a fleet where every row is identical teaches nothing.
   VAN-131 runs warm for seven and a half minutes and comes back into range, so the record shows
   an excursion that cleared with no alert; its clock never reaches ten minutes, which keeps the
   headline alert the scenario's own VAN-087 rather than an ambient van's (QA round 2, D-106/107).
   VAN-204 goes quiet, the rest are cold. */
const OTHERS = [
  { id: "VAN-012", corridor: "VA-Fairfax", driver: "A. Osei", plan: () => 1.9 },
  { id: "VAN-044", corridor: "DC-Northeast", driver: "L. Moreno", plan: () => 2.1 },
  { id: "VAN-063", corridor: "MD-Baltimore", driver: "S. Patel", plan: () => 1.6 },
  { id: "VAN-098", corridor: "VA-Richmond", driver: "T. Nguyen", plan: () => 2.4 },
  { id: "VAN-131", corridor: "VA-Alexandria", driver: "K. Boateng", plan: (i) => (i >= 4 && i < 19 ? 4.0 : 2.0) },
  { id: "VAN-156", corridor: "DC-Northeast", driver: "R. Alvarez", plan: () => 2.3 },
  { id: "VAN-204", corridor: "MD-Baltimore", driver: "D. Kim", plan: () => 2.0, goesSilentAt: 18 },
];

const state = {
  vans: [],
  index: 0,
  start: 0,
  playing: true,
  acks: [],
  ackTarget: null,
  finished: false,
  timer: null,
};

function clockLabel(ms) {
  return new Date(ms).toISOString().slice(11, 19);
}

function fahrenheitLabel(value) {
  return `${value.toFixed(1)} °F`;
}

function addFeed(kind, atMs, text) {
  const item = document.createElement("li");
  item.className = kind;
  const time = document.createElement("time");
  time.dateTime = new Date(atMs).toISOString();
  time.textContent = `${clockLabel(atMs)} UTC`;
  item.append(time, document.createTextNode(text));
  feed.prepend(item);
  feedEmpty.hidden = true;
}

/* Every entry keeps the state the rule held at the moment it happened, and the event's own
   name: the crossing and the ten-minute alert are both `opened` on the board (one red rule) but
   they are different events on the record, and they are not the state at export time. */
function record(van, kind, atMs, text, event = kind) {
  const entry = { kind, atMs, text, event, state: van.snapshot.state };
  van.record.push(entry);
  addFeed(kind, atMs, `${van.id} — ${text}`);
  return entry;
}

function advance() {
  if (state.finished) return;
  const next = state.index + 1;
  if (next >= state.vans[0].scenario.readings.length) {
    state.finished = true;
    stop();
    render();
    return;
  }
  state.index = next;
  const atMs = state.start + next * READINGS_MS;

  for (const van of state.vans) {
    if (van.goesSilentAt !== undefined) {
      const events = next >= van.goesSilentAt ? tick(van.snapshot, atMs, DEFAULT_CONFIG) : [];
      for (const event of events) {
        if (event.kind === "no_signal") {
          record(van, "nosignal", atMs, `has sent nothing for ten minutes — its dispatcher has been told.`);
        }
        if (event.kind === "signal_restored") {
          record(van, "cleared", atMs, "is reporting again.");
        }
      }
      continue;
    }
    const celsius = van.plan(next);
    const before = van.snapshot.state;
    const events = step(van.snapshot, { at: atMs, tempC: celsius }, DEFAULT_CONFIG);
    for (const event of events) {
      if (event.kind === "excursion_started") {
        record(
          van,
          "opened",
          atMs,
          `crossed 38 °F (${fahrenheitLabel(event.detail.temp_f)}) — the ten-minute clock is running.`,
          "excursion_started",
        );
      }
      if (event.kind === "alert_opened") {
        record(
          van,
          "opened",
          atMs,
          `has been above 38 °F for ${event.detail.excursion_minutes.toFixed(0)} minutes — ALERT raised, one SMS to the driver and every on-call dispatcher.`,
          "alert_opened",
        );
      }
      if (event.kind === "excursion_cleared") {
        record(van, "cleared", atMs, `came back into range after ${event.detail.excursion_minutes.toFixed(1)} minutes (${fahrenheitLabel(event.detail.temp_f)}).`);
      }
    }
    if (before !== van.snapshot.state && van.snapshot.state === WATCH && before === OK) {
      record(van, "watching", atMs, "is running warm — watching, no alert yet.");
    }
  }
  render();
}

function started() {
  return state.vans.reduce((total, van) => total + van.record.length, 0) > 0;
}

function playingNow() {
  return state.playing && !state.finished;
}

function play() {
  if (state.finished) return;
  state.playing = true;
  schedule();
  render();
}

function stop() {
  state.playing = false;
  if (state.timer) {
    clearInterval(state.timer);
    state.timer = null;
  }
}

function schedule() {
  if (state.timer) clearInterval(state.timer);
  state.timer = setInterval(() => {
    if (!playingNow()) return;
    advance();
  }, TICK_MS);
}

function acknowledged(van) {
  return state.acks.some((ack) => ack.vehicle === van.id);
}

function render() {
  const lead = state.vans[0];
  const atMs = state.start + state.index * READINGS_MS;
  clock.textContent = clockLabel(atMs);
  indexLabel.textContent = String(state.index);

  const openAlert = state.vans.find((van) => van.snapshot.state === ALERT);
  const excursion = state.vans.find((van) => van.snapshot.state === EXCURSION);
  const stale = state.vans.find((van) => van.snapshot.state === "STALE");
  banner.className = "banner";

  if (openAlert) {
    const quiet = acknowledged(openAlert) ? " Acknowledged — the corrective-action note is in the feed." : "";
    banner.classList.add("alert");
    banner.textContent = `ALERT — ${openAlert.id} (${openAlert.corridor}), ${fahrenheitLabel(
      openAlert.snapshot.lastTempF,
    )} for ${Math.round(openAlert.snapshot.excursionSeconds / 60)} minutes. ${quiet}`.trim();
  } else if (excursion) {
    banner.classList.add("excursion");
    banner.textContent = `Watching ${excursion.id}: ${fahrenheitLabel(excursion.snapshot.lastTempF)}, ${(
      excursion.snapshot.excursionSeconds / 60
    ).toFixed(1)} of the 10 minutes above 38 °F. No alert yet.`;
  } else if (state.finished) {
    banner.textContent = `Scenario finished at ${clockLabel(atMs)} UTC. The alert opened once, the note is on the record, and the CSV holds every reading.`;
  } else if (stale) {
    banner.textContent = `No alert. ${stale.id} stopped reporting and is shown as stale rather than healthy.`;
  } else {
    banner.textContent = `All vans in range at ${clockLabel(atMs)} UTC. ${lead.id} is ${fahrenheitLabel(
      lead.snapshot.lastTempF ?? 0,
    )}.`;
  }

  fleetBody.textContent = "";
  fleetText.textContent = "";
  for (const van of state.vans) {
    const row = document.createElement("tr");
    row.className = van.snapshot.state;

    const cells = [
      van.id,
      van.corridor,
      van.driver,
      van.snapshot.lastTempF === null ? "—" : fahrenheitLabel(van.snapshot.lastTempF),
    ];
    for (const value of cells) {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.append(cell);
    }

    const stateCell = document.createElement("td");
    const pill = document.createElement("span");
    pill.className = `pill ${van.snapshot.state}`;
    pill.textContent = van.snapshot.state;
    stateCell.append(pill);
    row.append(stateCell);

    const clockCell = document.createElement("td");
    clockCell.textContent =
      van.snapshot.state === ALERT || van.snapshot.state === EXCURSION
        ? `${(van.snapshot.excursionSeconds / 60).toFixed(1)} min`
        : "—";
    row.append(clockCell);

    const actionCell = document.createElement("td");
    if (van.snapshot.state === ALERT && !acknowledged(van)) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Acknowledge & log note";
      button.addEventListener("click", () => openDialog(van));
      actionCell.append(button);
    } else if (van.snapshot.state === ALERT) {
      actionCell.textContent = "Acknowledged";
    } else {
      actionCell.textContent = "—";
    }
    row.append(actionCell);
    fleetBody.append(row);

    const line = document.createElement("li");
    const temperature = van.snapshot.lastTempF;
    line.textContent = `${van.id}, ${van.corridor}, driver ${van.driver}: ${
      temperature === null ? "no reading yet" : fahrenheitLabel(temperature)
    } — ${STATE_WORDS[van.snapshot.state] ?? van.snapshot.state}.`;
    fleetText.append(line);
  }

  playButton.textContent = playingNow() ? "Pause" : "Play";
  playButton.setAttribute("aria-pressed", String(playingNow()));
  playButton.disabled = state.finished;
  stepButton.disabled = state.finished;
  exportButton.disabled = !started();
}

function openDialog(van) {
  stop();
  state.ackTarget = van;
  render();
  ackFor.textContent = `${van.id} · ${van.corridor} · ${fahrenheitLabel(van.snapshot.lastTempF)} · ${Math.round(
    van.snapshot.excursionSeconds / 60,
  )} minutes above 38 °F.`;
  ackNote.value = "";
  ackError.hidden = true;
  dialog.showModal();
  ackNote.focus();
}

form.addEventListener("submit", (event) => {
  const van = state.ackTarget ?? state.vans.find((candidate) => candidate.snapshot.state === ALERT && !acknowledged(candidate));
  if (event.submitter?.value !== "ack") {
    state.ackTarget = null;
    dialog.close();
    if (!state.finished) play();
    return;
  }
  const note = ackNote.value.trim();
  if (van && note.length < 4) {
    event.preventDefault();
    ackError.hidden = false;
    ackNote.focus();
    return;
  }
  if (van) {
    const atMs = state.start + state.index * READINGS_MS;
    state.acks.push({ vehicle: van.id, atMs, note });
    record(van, "acknowledged", atMs, `acknowledged by a dispatcher: “${note}”. The acknowledgement is a new event; the alert itself is never edited.`);
  }
  state.ackTarget = null;
  dialog.close();
  if (!state.finished) play();
});

playButton.addEventListener("click", () => {
  if (playingNow()) stop();
  else play();
  render();
});

stepButton.addEventListener("click", () => {
  stop();
  advance();
});

resetButton.addEventListener("click", () => {
  window.location.reload();
});

/* The state the lead van's rule held at each reading it has taken, replayed from the same
   scenario through the same rule. The export needs the state at the row's own moment: reading
   the live snapshot inside the loop labelled a 36.0 °F reading EXCURSION once the reefer failed.
   The replay starts where the board starts (one reading at the depot) and follows the same
   readings the board stepped, so the two cannot drift. */
function statesThrough(van, uptoIndex) {
  const replayed = snapshot();
  const states = [];
  for (let index = 0; index <= uptoIndex; index += 1) {
    step(replayed, { at: state.start + index * READINGS_MS, tempC: van.plan(index) }, DEFAULT_CONFIG);
    states.push(replayed.state);
  }
  return states;
}

exportButton.addEventListener("click", () => {
  const lines = [["vehicle", "recorded_at_utc", "temp_c", "temp_f", "state", "event"].join(",")];
  for (const van of state.vans) {
    for (const entry of van.record) {
      if (entry.kind === "opened" || entry.kind === "cleared" || entry.kind === "acknowledged") {
        lines.push([van.id, new Date(entry.atMs).toISOString(), "", "", entry.state, entry.event].join(","));
      }
    }
  }
  const lead = state.vans[0];
  const states = statesThrough(lead, state.index);
  for (let index = 0; index <= state.index; index += 1) {
    const celsius = lead.plan(index);
    const fahrenheit = (celsius * 9.0) / 5.0 + 32.0;
    lines.push(
      [
        lead.id,
        new Date(state.start + index * READINGS_MS).toISOString(),
        celsius.toFixed(1),
        fahrenheit.toFixed(1),
        states[index],
        "reading",
      ].join(","),
    );
  }
  for (const ack of state.acks) {
    lines.push(
      [ack.vehicle, new Date(ack.atMs).toISOString(), "", "", "ALERT", `ack_note: ${ack.note.replaceAll('"', "'")}`].join(","),
    );
  }
  const blob = new Blob([lines.join("\n") + "\n"], { type: "text/csv;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "VAN-087-cold-chain-record.csv";
  link.click();
  URL.revokeObjectURL(link.href);
});

async function main() {
  let scenario;
  try {
    const response = await fetch("van-087-scenario.json", { cache: "no-store" });
    if (!response.ok) throw new Error(`scenario answered ${response.status}`);
    scenario = await response.json();
  } catch (error) {
    banner.className = "banner alert";
    banner.textContent = `The scenario file could not be loaded (${error.message}), so there is nothing to play. Reload the page, or open it from the folder that holds van-087-scenario.json.`;
    playButton.disabled = true;
    stepButton.disabled = true;
    exportButton.disabled = true;
    return;
  }

  state.start = Date.parse(scenario.start);
  state.vans = [
    {
      id: scenario.vehicle,
      corridor: scenario.route,
      driver: scenario.driver,
      scenario,
      snapshot: snapshot(),
      plan: (index) => scenario.readings[index].c,
      record: [],
    },
    ...OTHERS.map((van) => ({
      id: van.id,
      corridor: van.corridor,
      driver: van.driver,
      scenario,
      snapshot: snapshot(),
      plan: van.plan,
      goesSilentAt: van.goesSilentAt,
      record: [],
    })),
  ];
  // One reading at the depot before the clock starts, so the board is never blank.
  for (const van of state.vans) {
    step(van.snapshot, { at: state.start, tempC: van.plan(0) }, DEFAULT_CONFIG);
  }
  render();
  schedule();
}

main();
