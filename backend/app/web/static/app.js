"use strict";

const TOKEN_KEY = "northstar.token";
const API = "/api/v1";
const REFRESH_MS = 15000;
const STATE_TEXT = {
  OK: "in range",
  WATCH: "watch",
  EXCURSION: "excursion",
  ALERT: "alert",
  STALE: "stale",
  NO_SIGNAL: "not reporting",
  NO_DATA: "no data",
};

const $ = (id) => document.getElementById(id);
const state = { me: null, fleet: [], alerts: [], map: null, markers: new Map(), timer: null, pending: {}, shift: null };

function token() { return sessionStorage.getItem(TOKEN_KEY); }
function setToken(value) { if (value) sessionStorage.setItem(TOKEN_KEY, value); else sessionStorage.removeItem(TOKEN_KEY); }

function showError(message) {
  const box = $("global-error");
  if (!message) { box.hidden = true; box.textContent = ""; return; }
  box.textContent = message;
  box.hidden = false;
}

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers || {});
  if (token()) headers.Authorization = "Bearer " + token();
  let body = options.body;
  if (body && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch(API + path, { method: options.method || "GET", headers, body });
  if (response.status === 401 && path !== "/auth/login") {
    setToken(null);
    render();
    throw new Error("Your session ended. Sign in again.");
  }
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!response.ok) {
    const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : "The server answered " + response.status;
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return data;
}

const fmtTime = (value) => value ? new Date(value).toLocaleString("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit" }) : "—";
const fmtAge = (seconds) => {
  if (seconds === null || seconds === undefined) return "no reading";
  if (seconds < 90) return Math.round(seconds) + " s ago";
  if (seconds < 3600) return Math.round(seconds / 60) + " min ago";
  return (seconds / 3600).toFixed(1) + " h ago";
};
const fmtTemp = (value) => value === null || value === undefined ? "—" : value.toFixed(1) + " °F";

/* ---------- chrome ---------- */

const SECTIONS = {
  dashboard: { label: "Dashboard", roles: ["dispatcher", "fleet_manager"] },
  alerts: { label: "Alerts", roles: ["dispatcher", "fleet_manager"] },
  reports: { label: "FSMA reports", roles: ["fleet_manager"] },
  driver: { label: "My shift", roles: ["driver"] },
};

function renderNav(active) {
  const nav = $("nav");
  nav.replaceChildren();
  const allowed = ["dashboard", "alerts", "driver", "reports"].filter((key) => SECTIONS[key].roles.includes(state.me.role));
  nav.hidden = allowed.length === 0;
  for (const key of allowed) {
    const loud = key === "alerts" ? state.alerts.filter((a) => a.status !== "RESOLVED").length : 0;
    const button = el("button", { type: "button", text: SECTIONS[key].label + (loud ? " (" + loud + ")" : ""), onclick: () => go(key) });
    if (key === active) button.setAttribute("aria-current", "page");
    nav.append(button);
  }
}

function go(view) {
  if (!state.me) return;
  const allowed = SECTIONS[view] ? SECTIONS[view].roles.includes(state.me.role) : false;
  const target = allowed ? view : (state.me.role === "driver" ? "driver" : "dashboard");
  for (const section of document.querySelectorAll("main > section")) section.hidden = section.id !== "view-" + target;
  $("view-login").hidden = target !== undefined;
  renderNav(target);
  if (target === "dashboard") { loadFleetAndAlerts(); }
  if (target === "alerts") { loadAlerts().then(renderAlertList).catch(report); }
  if (target === "driver") { loadShift(); }
}

function report(error) { showError(error && error.message ? error.message : String(error)); }

/* ---------- session ---------- */

async function boot() {
  $("login-form").addEventListener("submit", onLogin);
  $("signout").addEventListener("click", () => { setToken(null); state.me = null; location.hash = ""; location.reload(); });
  $("ack-form").addEventListener("submit", onAcknowledge);
  $("ack-cancel").addEventListener("click", () => $("ack-dialog").close());
  $("resolve-form").addEventListener("submit", onResolve);
  $("resolve-cancel").addEventListener("click", () => $("resolve-dialog").close());
  if (!token()) { render(); return; }
  try {
    state.me = await api("/auth/me");
    render();
  } catch {
    setToken(null);
    render();
  }
}

function render() {
  const signedIn = Boolean(state.me);
  $("signout").hidden = !signedIn;
  $("whoami").textContent = signedIn ? state.me.name + " · " + state.me.role.replace("_", " ") : "";
  $("view-login").hidden = signedIn;
  if (!signedIn) {
    $("nav").hidden = true;
    for (const section of document.querySelectorAll("main > section")) if (section.id !== "view-login") section.hidden = true;
    if (state.timer) { clearInterval(state.timer); state.timer = null; }
    return;
  }
  const wanted = (location.hash || "").replace("#", "");
  go(wanted || (state.me.role === "driver" ? "driver" : "dashboard"));
}

async function onLogin(event) {
  event.preventDefault();
  const email = $("email").value.trim();
  const password = $("password").value;
  const errorBox = $("login-error");
  errorBox.hidden = true;
  if (!email || !password) { errorBox.textContent = "Enter your email and password."; errorBox.hidden = false; return; }
  const submit = $("login-submit");
  submit.disabled = true;
  submit.textContent = "Signing in…";
  try {
    const pair = await api("/auth/login", { method: "POST", body: { email, password } });
    setToken(pair.access);
    state.me = await api("/auth/me");
    $("password").value = "";
    render();
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    submit.disabled = false;
    submit.textContent = "Sign in";
  }
}

/* ---------- dashboard ---------- */

async function loadFleetAndAlerts() {
  try {
    const [fleet, alerts] = await Promise.all([api("/fleet"), api("/alerts")]);
    state.fleet = fleet.fleet;
    state.alerts = alerts.alerts || [];
    showError(null);
    renderDashboard();
  } catch (error) {
    showError("Could not refresh the fleet: " + error.message);
  }
  if (state.timer) clearInterval(state.timer);
  state.timer = setInterval(() => {
    if (!$("view-dashboard").hidden) loadFleetAndAlerts();
  }, REFRESH_MS);
}

function renderDashboard() {
  $("as-of").textContent = "Updated " + new Date().toLocaleTimeString("en-US", { timeZone: "America/New_York" }) + " · refreshes every 15 seconds";
  $("fleet-count").textContent = "(" + state.fleet.length + ")";
  renderBanners();
  renderMap();
  renderMapText();
  renderFleetTable();
  renderFeed();
}

function openAlerts() {
  return state.alerts.filter((alert) => alert.status !== "RESOLVED");
}

function renderBanners() {
  const box = $("banners");
  box.replaceChildren();
  const loud = openAlerts().filter((alert) => alert.state === "ALERT");
  if (!loud.length) {
    if (openAlerts().some((alert) => alert.status === "OPEN")) {
      box.append(el("p", { class: "empty", text: "No van is above 38 °F right now. Any acknowledged alert stays in the feed until it is resolved." }));
    }
    return;
  }
  for (const alert of loud) {
    box.append(el("div", { class: "banner-alert", role: "status" },
      el("strong", { text: (alert.vehicle_id || "") + " is above 38 °F" }),
      el("span", { text: fmtTemp(alert.temp_f) + " for " + (alert.minutes === null || alert.minutes === undefined ? "10+" : Math.round(alert.minutes)) + " min · alert " + alert.alert_key }),
      el("button", { class: "btn", type: "button", text: alert.status === "OPEN" || alert.status === "alerted" ? "Acknowledge & log note" : "Acknowledge & log note", onclick: () => openAck(alert) })
    ));
  }
}

function statePin(row) { return "pin-dot state-" + (row.state || "NO_DATA"); }

function renderMap() {
  const box = $("map");
  if (!window.L) {
    box.replaceChildren(el("p", { class: "empty", style: "margin:0", text: "The map could not load here. The table and the text list below show the whole fleet." }));
    return;
  }
  if (!state.map) {
    state.map = window.L.map(box, { scrollWheelZoom: false }).setView([39.0, -77.2], 8);
    window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap contributors" }).addTo(state.map);
  }
  const seen = new Set();
  for (const row of state.fleet) {
    if (row.lat === null || row.lng === null) continue;
    seen.add(row.vehicle_id);
    const icon = window.L.divIcon({ className: "", html: '<span class="pin-dot ' + "state-" + row.state + '"></span>', iconSize: [14, 14] });
    const label = row.vehicle_id + " · " + fmtTemp(row.temp_f) + " · " + (STATE_TEXT[row.state] || row.state);
    const existing = state.markers.get(row.vehicle_id);
    if (existing) { existing.setLatLng([row.lat, row.lng]).setIcon(icon); existing.bindTooltip(label); }
    else state.markers.set(row.vehicle_id, window.L.marker([row.lat, row.lng], { icon, title: label }).bindTooltip(label).addTo(state.map));
  }
  for (const [id, marker] of state.markers) if (!seen.has(id)) { state.map.removeLayer(marker); state.markers.delete(id); }
}

function renderMapText() {
  const list = $("map-text");
  list.replaceChildren();
  if (!state.fleet.length) { list.append(el("li", { text: "No vehicles yet — import the vehicle master." })); return; }
  const rows = [...state.fleet].sort((a, b) => severity(b) - severity(a) || String(a.vehicle_id).localeCompare(String(b.vehicle_id)));
  for (const row of rows) {
    list.append(el("li", null,
      el("span", { class: statePin(row) }),
      el("strong", { text: row.vehicle_id }),
      " · " + fmtTemp(row.temp_f) + " · " + (STATE_TEXT[row.state] || row.state) + " · " + (row.corridor || "no corridor") +
      (row.lat === null || row.lng === null ? " · no position" : " · " + row.lat.toFixed(4) + ", " + row.lng.toFixed(4))
    ));
  }
}

function severity(row) { return ["ALERT", "EXCURSION", "NO_SIGNAL", "STALE", "WATCH", "NO_DATA", "OK"].indexOf(row.state) === -1 ? -1 : 7 - ["ALERT", "EXCURSION", "NO_SIGNAL", "STALE", "WATCH", "NO_DATA", "OK"].indexOf(row.state); }

function renderFleetTable() {
  const box = $("fleet-table");
  box.replaceChildren();
  if (!state.fleet.length) {
    box.append(el("p", { class: "empty", text: "No vehicles yet. A fleet manager imports the vehicle master under FSMA reports." }));
    return;
  }
  const rows = [...state.fleet].sort((a, b) => severity(b) - severity(a));
  box.append(el("table", null,
    el("caption", { class: "muted", text: "35 vans, warmest and most urgent first" }),
    el("thead", null, el("tr", null, ["Vehicle", "Driver", "Corridor", "Temperature", "State", "Excursion", "Last reading", "Position"].map((h) => el("th", { scope: "col", text: h })))),
    el("tbody", null, rows.map((row) => el("tr", { class: "row-" + row.state },
      el("th", { scope: "row", text: row.vehicle_id }),
      el("td", { text: row.driver || "—" }),
      el("td", { text: row.corridor || "—" }),
      el("td", { text: fmtTemp(row.temp_f) }),
      el("td", null, el("span", { class: statePin(row) }), STATE_TEXT[row.state] || row.state),
      el("td", { text: row.excursion_minutes ? Math.round(row.excursion_minutes) + " min" : "—" }),
      el("td", { text: fmtAge(row.age_s) }),
      el("td", { text: row.lat === null || row.lng === null ? "no position" : row.lat.toFixed(3) + ", " + row.lng.toFixed(3) })
    )))
  ));
}

function renderFeed() {
  const box = $("alert-feed");
  box.replaceChildren();
  const alerts = openAlerts().slice(0, 6);
  if (!alerts.length) {
    box.append(el("p", { class: "empty", text: "Nothing open. When a van runs warm for ten minutes its alert appears here and on every dispatcher's screen." }));
    return;
  }
  for (const alert of alerts) {
    const acknowledged = alert.acknowledged_at ? "Acknowledged " + fmtTime(alert.acknowledged_at) + " — " + (alert.ack_note || "") : "Waiting for a dispatcher to acknowledge";
    box.append(el("div", { class: "card alert-item", style: "margin:0 0 10px" },
      el("h3", { text: alert.vehicle_id + " · " + (STATE_TEXT[alert.state] || alert.state) }),
      el("p", { class: "muted", text: fmtTemp(alert.temp_f) + " · " + (alert.minutes ? Math.round(alert.minutes) + " min above 38 °F" : "just crossed") + " · opened " + fmtTime(alert.opened_at) }),
      el("p", { text: acknowledged }),
      el("div", { class: "actions" },
        el("button", { class: "btn", type: "button", text: "Acknowledge & log note", onclick: () => openAck(alert) }),
        alert.acknowledged_at ? el("button", { class: "btn secondary", type: "button", text: "Resolve", onclick: () => openResolve(alert) }) : null
      )
    ));
  }
}

/* ---------- acknowledge / resolve ---------- */

function openAck(alert) {
  state.pending.alert = alert;
  $("ack-subject").textContent = alert.vehicle_id + " · " + fmtTemp(alert.temp_f) + " · " + alert.alert_key;
  $("ack-note").value = "";
  $("ack-error").hidden = true;
  $("ack-dialog").showModal();
  $("ack-note").focus();
}

async function onAcknowledge(event) {
  event.preventDefault();
  const alert = state.pending.alert;
  const note = $("ack-note").value.trim();
  const errorBox = $("ack-error");
  if (!alert) return;
  if (note.length < 3) { errorBox.textContent = "Write what you did — at least three characters."; errorBox.hidden = false; return; }
  const submit = $("ack-submit");
  submit.disabled = true;
  try {
    await api("/alerts/" + encodeURIComponent(alert.alert_key) + "/acknowledge", { method: "POST", body: { note } });
    $("ack-dialog").close();
    await loadFleetAndAlerts();
    showError(null);
  } catch (error) {
    errorBox.textContent = error.status === 409 ? "Someone already acknowledged this alert — the first note stands." : error.message;
    errorBox.hidden = false;
  } finally {
    submit.disabled = false;
  }
}

function openResolve(alert) {
  state.pending.alert = alert;
  $("resolve-subject").textContent = alert.vehicle_id + " · " + alert.alert_key;
  $("resolve-note").value = "";
  $("resolve-force").checked = false;
  $("resolve-error").hidden = true;
  $("resolve-dialog").showModal();
}

async function onResolve(event) {
  event.preventDefault();
  const alert = state.pending.alert;
  if (!alert) return;
  const note = $("resolve-note").value.trim();
  const errorBox = $("resolve-error");
  if (note.length < 3) { errorBox.textContent = "Write how it was resolved."; errorBox.hidden = false; return; }
  try {
    await api("/alerts/" + encodeURIComponent(alert.alert_key) + "/resolve", { method: "POST", body: { note, force: $("resolve-force").checked } });
    $("resolve-dialog").close();
    await loadFleetAndAlerts();
    if (!$("view-alerts").hidden) renderAlertList();
  } catch (error) {
    errorBox.textContent = error.status === 409 ? "This alert cannot be resolved yet: " + error.message : error.message;
    errorBox.hidden = false;
  }
}

/* ---------- alerts page ---------- */

async function loadAlerts() {
  const data = await api("/alerts");
  state.alerts = data.alerts || [];
  return state.alerts;
}

function renderAlertList() {
  const box = $("alert-list");
  box.replaceChildren();
  if (!state.alerts.length) {
    box.append(el("p", { class: "empty", text: "No alerts have been raised. A silent van is flagged as not reporting rather than shown as healthy." }));
    return;
  }
  const rows = [...state.alerts].sort((a, b) => String(b.opened_at).localeCompare(String(a.opened_at)));
  for (const alert of rows) {
    box.append(el("div", { class: "card alert-item" },
      el("h3", { text: alert.vehicle_id + " · " + (STATE_TEXT[alert.state] || alert.state) + " · " + alert.status }),
      el("p", { class: "muted", text: fmtTemp(alert.temp_f) + " · " + (alert.minutes ? Math.round(alert.minutes) + " min above 38 °F" : "") + " · opened " + fmtTime(alert.opened_at) }),
      el("p", { text: alert.acknowledged_at ? "Note: " + (alert.ack_note || "") : "Not acknowledged yet." }),
      alert.resolve_note ? el("p", { text: "Resolution: " + alert.resolve_note }) : null,
      el("div", { class: "actions" },
        alert.acknowledged_at ? null : el("button", { class: "btn", type: "button", text: "Acknowledge & log note", onclick: () => openAck(alert) }),
        alert.status !== "RESOLVED" && alert.acknowledged_at ? el("button", { class: "btn secondary", type: "button", text: "Resolve", onclick: () => openResolve(alert) }) : null
      )
    ));
  }
}

/* ---------- driver ---------- */

async function loadShift() {
  const panel = $("driver-panel");
  panel.replaceChildren(el("p", { class: "muted", text: "Loading your shift…" }));
  try {
    state.shift = await api("/driver/shifts/current");
    renderShift();
  } catch (error) {
    if (error.status === 404) { panel.replaceChildren(startForm()); return; }
    panel.replaceChildren(el("p", { class: "error", text: error.message }));
  }
}

function startForm(message) {
  const form = el("form", { class: "card", id: "start-form" },
    el("h3", { text: "Start your shift" }),
    el("p", { class: "muted", text: "One shift per day. Take the reefer photo before you set off." }),
    el("label", { for: "vehicle-id", text: "Vehicle" }),
    el("input", { id: "vehicle-id", name: "vehicle", required: true, autocomplete: "off", placeholder: "VAN-087" }),
    el("label", { for: "pretrip-temp", text: "Reefer temperature now (°F)" }),
    el("input", { id: "pretrip-temp", name: "temp", type: "number", step: "0.1", min: "-60", max: "80", required: true }),
    el("label", { for: "pretrip-photo", text: "Pre-trip photo of the reefer display" }),
    el("input", { id: "pretrip-photo", name: "photo", type: "file", accept: "image/png,image/jpeg", required: true }),
    el("label", { for: "route-stops", text: "Today's stops, one per line (dispatch sends these)" }),
    el("textarea", { id: "route-stops", rows: "3" }, "Baltimore Cold Storage, 39.2904, -76.6122\nAnnapolis Market, 38.9784, -76.4922\nJessup return depot, 39.1493, -76.7769"),
    el("p", { class: "error", id: "start-error", role: "alert", hidden: true }),
    el("div", { class: "actions" }, el("button", { class: "btn", type: "submit", id: "start-submit", text: "Start shift" }))
  );
  form.addEventListener("submit", onStartShift);
  const wrap = el("div");
  if (message) wrap.append(el("p", { class: "notice", text: message }));
  wrap.append(form);
  return wrap;
}

function readFileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(new Error("That file could not be read."));
    reader.readAsDataURL(file);
  });
}

async function onStartShift(event) {
  event.preventDefault();
  const errorBox = $("start-error");
  errorBox.hidden = true;
  const vehicle = $("vehicle-id").value.trim();
  const temp = Number($("pretrip-temp").value);
  const photo = $("pretrip-photo").files[0];
  if (!vehicle) { errorBox.textContent = "Enter the van you are driving."; errorBox.hidden = false; return; }
  if (!Number.isFinite(temp)) { errorBox.textContent = "Enter the reefer temperature."; errorBox.hidden = false; return; }
  if (!photo) { errorBox.textContent = "Take the pre-trip photo first."; errorBox.hidden = false; return; }
  if (photo.size > 5 * 1024 * 1024) { errorBox.textContent = "That photo is larger than 5 MB."; errorBox.hidden = false; return; }
  const submit = $("start-submit");
  submit.disabled = true;
  submit.textContent = "Starting…";
  try {
    const photo_base64 = await readFileBase64(photo);
    const stops = $("route-stops").value.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
      const [name, lat, lng] = line.split(",").map((part) => part.trim());
      return { name: name || "Stop", lat: lat === undefined || lat === "" ? null : Number(lat), lng: lng === undefined || lng === "" ? null : Number(lng) };
    });
    state.shift = await api("/driver/shifts/start", { method: "POST", body: { vehicle_id: vehicle, pretrip_temp_f: temp, photo_base64, photo_mime: photo.type || "image/jpeg", stops } });
    renderShift();
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    submit.disabled = false;
    submit.textContent = "Start shift";
  }
}

function renderShift() {
  const panel = $("driver-panel");
  const shift = state.shift;
  panel.replaceChildren();
  if (!shift) { panel.append(startForm()); return; }
  const head = el("div", { class: "card" },
    el("h3", { text: shift.vehicle_id + (shift.shipment ? " · " + shift.shipment.code : "") }),
    el("p", { class: "muted", text: "Started " + fmtTime(shift.started_at) + " · pre-trip " + shift.pretrip_temp_f.toFixed(1) + " °F · photo fingerprint " + shift.pretrip_photo_sha256.slice(0, 12) + "…" }),
    shift.ended_at ? el("p", { class: "notice", text: "Shift ended " + fmtTime(shift.ended_at) }) : el("div", { class: "actions" }, el("button", { class: "btn secondary", type: "button", text: "End shift", onclick: onEndShift }))
  );
  panel.append(head);
  if (!shift.stops.length) panel.append(el("p", { class: "empty", text: "This vehicle has no stops on today's route." }));
  for (const stop of shift.stops) panel.append(stopCard(stop));
}

async function onEndShift() {
  try { state.shift = await api("/driver/shifts/end", { method: "POST" }); renderShift(); }
  catch (error) { showError(error.message); }
}

function stopCard(stop) {
  const card = el("article", { class: "stop" });
  card.append(el("h3", { text: stop.seq + ". " + stop.name }));
  card.append(el("p", { class: "muted", text: stop.arrived_at ? "Arrived " + fmtTime(stop.arrived_at) : "Not arrived yet" }));
  if (!stop.arrived_at) {
    card.append(el("div", { class: "actions" }, el("button", { class: "btn", type: "button", text: "I have arrived", onclick: async () => {
      try { await api("/driver/stops/" + stop.id + "/arrive", { method: "POST" }); await loadShift(); }
      catch (error) { showError(error.message); }
    } })));
    return card;
  }
  if (stop.pod_at) {
    card.append(el("p", { class: "notice", text: "Delivered to " + (stop.recipient_name || "the recipient") + " at " + fmtTime(stop.pod_at) }));
    return card;
  }
  const canvas = el("canvas", { width: 600, height: 160, tabindex: "0", "aria-label": "Signature pad: draw with a finger or pointer" });
  const recipient = el("input", { type: "text", placeholder: "Recipient name", "aria-label": "Recipient name", required: true });
  const errorBox = el("p", { class: "error", role: "alert", hidden: true });
  const context = canvas.getContext("2d");
  context.lineWidth = 2.4;
  context.lineCap = "round";
  context.strokeStyle = "#12202c";
  let drawing = false;
  let inked = false;
  const point = (event) => {
    const box = canvas.getBoundingClientRect();
    return { x: (event.clientX - box.left) * (canvas.width / box.width), y: (event.clientY - box.top) * (canvas.height / box.height) };
  };
  canvas.addEventListener("pointerdown", (event) => { drawing = true; inked = true; canvas.setPointerCapture(event.pointerId); const p = point(event); context.beginPath(); context.moveTo(p.x, p.y); });
  canvas.addEventListener("pointermove", (event) => { if (!drawing) return; const p = point(event); context.lineTo(p.x, p.y); context.stroke(); });
  canvas.addEventListener("pointerup", () => { drawing = false; });
  const clear = el("button", { class: "btn secondary", type: "button", text: "Clear signature", onclick: () => { context.clearRect(0, 0, canvas.width, canvas.height); inked = false; } });
  const save = el("button", { class: "btn", type: "button", text: "Save proof of delivery", onclick: async () => {
    errorBox.hidden = true;
    if (!recipient.value.trim()) { errorBox.textContent = "Enter who signed for the delivery."; errorBox.hidden = false; return; }
    if (!inked) { errorBox.textContent = "Ask the recipient to sign on the pad first."; errorBox.hidden = false; return; }
    save.disabled = true;
    try {
      await api("/driver/stops/" + stop.id + "/pod", { method: "POST", body: { recipient_name: recipient.value.trim(), signature_base64: canvas.toDataURL("image/png").split(",")[1], signature_mime: "image/png" } });
      await loadShift();
    } catch (error) {
      errorBox.textContent = error.status === 409 ? "This stop already has a proof of delivery." : error.message;
      errorBox.hidden = false;
      save.disabled = false;
    }
  } });
  card.append(el("label", { text: "Recipient signature" }), canvas, el("div", { class: "actions" }, recipient, clear), errorBox, el("div", { class: "actions" }, save));
  return card;
}

/* ---------- reports ---------- */

function initReports() {
  $("verify-btn").addEventListener("click", async () => {
    const out = $("verify-out");
    out.replaceChildren(el("p", { class: "muted", text: "Checking every chain…" }));
    try {
      const result = await api("/audit/verify");
      out.replaceChildren(
        el("p", { class: result.ok ? "notice" : "error", text: result.ok ? "Intact: every chain links end to end." : "Altered: " + result.chains.filter((chain) => !chain.ok).map((chain) => chain.table + " breaks at row " + chain.first_bad_row).join("; ") }),
        el("table", null,
          el("caption", { class: "muted", text: "Checked " + fmtTime(result.checked_at) }),
          el("thead", null, el("tr", null, ["Chain", "Rows", "Result", "First bad row"].map((h) => el("th", { scope: "col", text: h })))),
          el("tbody", null, result.chains.map((chain) => el("tr", null,
            el("th", { scope: "row", text: chain.table }),
            el("td", { text: chain.rows }),
            el("td", { text: chain.ok ? "links" : chain.reason || "broken" }),
            el("td", { text: chain.first_bad_row === null || chain.first_bad_row === undefined ? "—" : chain.first_bad_row })
          )))
        )
      );
    } catch (error) { out.replaceChildren(el("p", { class: "error", text: error.message })); }
  });

  $("export-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const format = event.submitter ? event.submitter.dataset.fmt : "json";
    const code = $("export-code").value.trim();
    if (!code) return;
    try {
      const response = await fetch(API + "/exports/shipments/" + encodeURIComponent(code) + "." + format, { headers: { Authorization: "Bearer " + token() } });
      if (!response.ok) { const detail = await response.json().catch(() => ({})); throw new Error(detail.detail || "Export failed (" + response.status + ")"); }
      const blob = await response.blob();
      const link = el("a", { href: URL.createObjectURL(blob), download: code + "." + format, text: "download " + code + "." + format });
      $("verify-out").replaceChildren(el("p", { class: "notice" }, "Export ready: ", link));
      link.click();
    } catch (error) { showError(error.message); }
  });

  $("import-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const report = $("import-report");
    const file = $("master-file").files[0];
    if (!file) { report.replaceChildren(el("p", { class: "error", text: "Choose the vehicle master CSV first." })); return; }
    const data = new FormData();
    data.append("file", file);
    const summary = $("summary-file").files[0];
    if (summary) data.append("corridor_summary", summary);
    const submit = $("import-submit");
    submit.disabled = true;
    try {
      const result = await api("/admin/vehicles/import?dry_run=" + ($("dry-run").checked ? "true" : "false"), { method: "POST", body: data });
      const parts = [el("p", { class: "notice", text: (result.dry_run ? "Rehearsal: " : "Imported: ") + result.added + " added, " + result.updated + " updated, " + result.unchanged + " unchanged, " + result.rejected.length + " rejected." })];
      if (result.rejected.length) {
        parts.push(el("table", null, el("thead", null, el("tr", null, ["Row", "Vehicle", "Why"].map((h) => el("th", { scope: "col", text: h })))), el("tbody", null, result.rejected.map((row) => el("tr", null, el("td", { text: row.row }), el("td", { text: row.vehicle_id || "—" }), el("td", { text: row.reason }))))));
      }
      if (result.warnings.length) parts.push(el("ul", null, result.warnings.map((warning) => el("li", { text: warning }))));
      report.replaceChildren(...parts);
    } catch (error) { report.replaceChildren(el("p", { class: "error", text: error.message })); }
    finally { submit.disabled = false; }
  });

  $("purge-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorBox = $("purge-error");
    errorBox.hidden = true;
    const before = $("purge-before").value;
    const reason = $("purge-reason").value.trim();
    if (!before) { errorBox.textContent = "Choose the cut-off date."; errorBox.hidden = false; return; }
    if (reason.length < 10) { errorBox.textContent = "Write a reason an auditor can read (ten characters or more)."; errorBox.hidden = false; return; }
    const dry = event.submitter ? event.submitter.dataset.dry === "1" : true;
    try {
      const result = await api("/admin/retention/purge", { method: "POST", body: { before: new Date(before + "T00:00:00Z").toISOString(), reason, dry_run: dry } });
      $("purge-out").replaceChildren(el("p", { class: result.total ? "notice" : "muted", text: (result.dry_run ? "Rehearsal: would remove " : "Removed ") + result.total + " rows (" + Object.entries(result.counts).map(([table, count]) => table + " " + count).join(", ") + ")" + (result.archive ? " · archive " + result.archive : "") }));
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  });
}

boot().then(() => { initReports(); });
