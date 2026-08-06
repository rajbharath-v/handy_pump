/*
  app.js

  Two jobs:
  1. Tab navigation (sidebar clicks show/hide the right panel)
  2. Dashboard: talk to the backend over WebSocket (live status) and
     REST (send commands), and drive the mimic animation from REAL data
     instead of a fake slider loop.
*/

// ---------- Tab navigation ----------
// Dashboard/Dispensing/Calibration/Timing/Common mode all share the sidebar
// layout (dash-grid). Settings is a full-screen takeover with its own icon
// menu and no sidebar, matching the real controller's touchscreen.
const dashGrid = document.querySelector(".dash-grid");
const settingsScreen = document.getElementById("settingsScreen");
const settingsGrid = document.getElementById("settingsGrid");
const settingsSub = document.getElementById("settingsSub");
const settingsSubContent = document.getElementById("settingsSubContent");

function showMainTab(tab) {
  document.querySelectorAll(".nav-item").forEach(b => b.classList.remove("active"));
  const navBtn = document.querySelector(`.nav-item[data-tab="${tab}"]`);
  navBtn.classList.add("active");
  document.querySelectorAll(".tab-panel").forEach(p => p.classList.add("hidden"));
  document.getElementById("tab-" + tab).classList.remove("hidden");
  document.getElementById("pageTitle").textContent = navBtn.querySelector("span").textContent;
  dashGrid.classList.remove("hidden");
  settingsScreen.classList.add("hidden");
}

document.querySelectorAll(".nav-item[data-tab]").forEach(btn => {
  btn.addEventListener("click", () => {
    if (btn.dataset.tab === "settings") {
      dashGrid.classList.add("hidden");
      settingsScreen.classList.remove("hidden");
      settingsGrid.classList.remove("hidden");
      settingsSub.classList.add("hidden");
      document.getElementById("pageTitle").textContent = "System Settings";
    } else {
      showMainTab(btn.dataset.tab);
    }
  });
});

// ---------- Settings sub-screens ----------
const SETTINGS_LABELS = {
  configuration: "Configuration",
  suckback: "Suck-Back",
  communication: "Communication",
  "external-control": "External control",
  "external-speed": "External Speed",
  "common-mode": "Common Mode",
};

document.querySelectorAll(".settings-tile[data-setting]").forEach(btn => {
  btn.addEventListener("click", () => {
    settingsGrid.classList.add("hidden");
    settingsSub.classList.remove("hidden");
    if (btn.dataset.setting === "communication") {
      renderCommunicationPanel();
    } else if (btn.dataset.setting === "configuration") {
      renderConfigurationPanel();
    } else if (btn.dataset.setting === "suckback") {
      renderSuckbackPanel();
    } else {
      settingsSubContent.className = "placeholder-card";
      settingsSubContent.innerHTML = `<p>${SETTINGS_LABELS[btn.dataset.setting]} — built next</p>`;
    }
  });
});

// ---------- Communication settings: port picker + connection check ----------
// COM port numbers get reassigned by Windows every time the adapter is
// unplugged/replugged, so this scans live instead of hardcoding one.
// The pump's manufacturer only documents 4 possible baud rates (1200/2400/
// 4800/9600) and a parity bit whose polarity (Even/Odd) isn't specified.
// Rather than guess, or decode unlabeled DIP switches on the driver board,
// this lets you cycle through the handful of real possibilities and use
// Check Connection to find the one that actually gets a response.
const BAUD_RATES = [1200, 2400, 4800, 9600];

function renderCommunicationPanel() {
  settingsSubContent.className = "comm-panel";
  settingsSubContent.innerHTML = `
    <div class="comm-row">
      <label>Serial port</label>
      <select id="portSelect"><option>Scanning…</option></select>
      <button class="btn btn-ghost" id="portRefreshBtn"><svg class="icon"><use href="#icon-repeat"></use></svg> Refresh</button>
    </div>
    <div class="comm-row">
      <label>Baud rate</label>
      <select id="baudSelect">${BAUD_RATES.map(b => `<option value="${b}">${b}</option>`).join("")}</select>
    </div>
    <div class="comm-row">
      <label>Parity</label>
      <select id="paritySelect">
        <option value="E">Even</option>
        <option value="O">Odd</option>
      </select>
    </div>
    <div class="comm-status" id="commStatus">Checking…</div>
    <div class="btn-row">
      <button class="btn btn-ghost" id="portCheckBtn">Check Connection</button>
      <button class="btn btn-primary" id="portSaveBtn">Save &amp; Reconnect</button>
    </div>
  `;
  document.getElementById("portRefreshBtn").addEventListener("click", loadPorts);
  document.getElementById("portCheckBtn").addEventListener("click", checkConnection);
  document.getElementById("portSaveBtn").addEventListener("click", saveComm);
  loadPorts();
  checkConnection();
}

function setCommStatus(text, cls) {
  const el = document.getElementById("commStatus");
  if (!el) return;
  el.textContent = text;
  el.className = "comm-status" + (cls ? " " + cls : "");
}

async function loadPorts() {
  const sel = document.getElementById("portSelect");
  sel.innerHTML = `<option>Scanning…</option>`;
  const [portsRes, settingsRes] = await Promise.all([
    fetch("/api/ports").then(r => r.json()),
    fetch("/api/settings").then(r => r.json()),
  ]);
  sel.innerHTML = "";
  if (portsRes.ports.length === 0) {
    sel.innerHTML = `<option value="">No ports found</option>`;
  } else {
    portsRes.ports.forEach(p => {
      const opt = document.createElement("option");
      opt.value = p.device;
      opt.textContent = `${p.device} — ${p.description}`;
      if (p.device === settingsRes.port) opt.selected = true;
      sel.appendChild(opt);
    });
  }
  document.getElementById("baudSelect").value = String(settingsRes.baudrate);
  document.getElementById("paritySelect").value = settingsRes.parity;
}

async function checkConnection() {
  setCommStatus("Checking…");
  const status = await fetch("/api/pump/check").then(r => r.json());
  setCommStatus(
    status.connected ? "Connected — pump responded" : "Not connected — no response from pump",
    status.connected ? "ok" : "fail"
  );
}

async function saveComm() {
  const sel = document.getElementById("portSelect");
  if (!sel.value) return;
  setCommStatus("Connecting…");
  const result = await fetch("/api/settings/comm", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      port: sel.value,
      baudrate: parseInt(document.getElementById("baudSelect").value, 10),
      parity: document.getElementById("paritySelect").value,
    })
  }).then(r => r.json());
  setCommStatus(
    result.connected ? "Connected — pump responded" : "Saved, but no response from pump",
    result.connected ? "ok" : "fail"
  );
}

// ---------- Configuration: pump head + tube size ----------
// We don't have a real pump head model to offer as options (only one head is
// wired up, and its exact model wasn't identified), so that field just shows
// what's known (OEM-KTB010) rather than a fake dropdown. Tube size IS real
// and selectable - Reference Flow Rate recalculates generically for whichever
// tube is picked, from the same TUBE_MAX_FLOW table used everywhere else.
function renderConfigurationPanel() {
  settingsSubContent.className = "comm-panel config-panel";
  settingsSubContent.innerHTML = `
    <div class="comm-row">
      <label>Pump head</label>
      <div class="config-readonly">precision control pump</div>
    </div>
    <div class="comm-row">
      <label>Tubing size</label>
      <select id="configTubeSelect"><option>Loading…</option></select>
    </div>
    <div class="config-flow-box">
      <div class="comm-panel-label">Reference Flow Rate</div>
      <div class="config-flow-row"><span>Max</span><span id="configFlowMax">--</span></div>
      <div class="config-flow-row"><span>Min</span><span id="configFlowMin">--</span></div>
    </div>
    <div class="btn-row">
      <button class="btn btn-primary" id="configSaveBtn">Save</button>
    </div>
  `;
  document.getElementById("configSaveBtn").addEventListener("click", saveTube);
  loadTubeConfig();
}

async function loadTubeConfig() {
  const [tubesRes, settingsRes] = await Promise.all([
    fetch("/api/tubes").then(r => r.json()),
    fetch("/api/settings").then(r => r.json()),
  ]);
  const sel = document.getElementById("configTubeSelect");
  sel.innerHTML = "";
  Object.keys(tubesRes.tubes).forEach(tube => {
    const opt = document.createElement("option");
    opt.value = tube;
    opt.textContent = tube;
    if (tube === settingsRes.tube) opt.selected = true;
    sel.appendChild(opt);
  });
  sel.addEventListener("change", () => updateFlowRefBox(tubesRes.tubes, tubesRes.max_rpm));
  updateFlowRefBox(tubesRes.tubes, tubesRes.max_rpm);
}

function updateFlowRefBox(tubes, maxRpm) {
  const tube = document.getElementById("configTubeSelect").value;
  const maxFlow = tubes[tube];
  // Min isn't a manufacturer-specified figure for this pump - it's the
  // calculated flow at 1 RPM, our own system's practical floor (see
  // calc_required_rpm's rpm >= 1 constraint used throughout Dispensing/Timing).
  const minFlow = (maxFlow / maxRpm) * 1;
  document.getElementById("configFlowMax").textContent = `${maxFlow.toFixed(2)} mL/min`;
  document.getElementById("configFlowMin").textContent = `${(minFlow * 1000).toFixed(2)} µL/min`;
}

async function saveTube() {
  const tube = document.getElementById("configTubeSelect").value;
  const result = await postJSON("/api/settings/tube", { tube });
  if (result.ok) {
    currentTube = result.tube;
    tubeText.textContent = currentTube;
    // Dispensing's Required RPM/Flow preview only recalculates on input
    // events - without this it kept showing numbers from the OLD tube
    // until you retyped Vol/Time, even though currentTube (and any actual
    // dispense) was already correctly using the new one.
    updateDispCalc();
  }
}

// ---------- Suck-Back: global angle, applied automatically wherever the
// pump reverses after dispensing (currently just Dispensing) - not
// re-entered per run, matching the old project and the real controller. ----------
function renderSuckbackPanel() {
  settingsSubContent.className = "comm-panel config-panel";
  settingsSubContent.innerHTML = `
    <div class="hint-box">
      Suck-back angle range: 0–360°.<br>
      When transferring viscous liquid, setting the suck-back angle can
      prevent liquid dripping when the pump stops. This applies globally,
      wherever the pump reverses after dispensing.
    </div>
    <div class="field">
      <label>Suck-Back Angle</label>
      <div class="field-input">
        <span class="time-stepper">
          <button type="button" class="step-btn" data-target="suckbackAngle" data-dir="-1">−</button>
          <input type="number" id="suckbackAngle" min="0" max="360" step="1" value="0" class="time-input" style="width:48px;">
          <button type="button" class="step-btn" data-target="suckbackAngle" data-dir="1">+</button>
        </span>
        <span>deg</span>
      </div>
    </div>
    <div class="btn-row">
      <button class="btn btn-primary" id="suckbackSaveBtn">Save</button>
    </div>
  `;
  document.getElementById("suckbackSaveBtn").addEventListener("click", saveSuckback);
  // Same reasoning as the Timing H/M/S fields (see the comment there): the
  // browser's own number-input max isn't reliably enforced while typing in
  // this app's webview, which is exactly what let this field silently cap
  // out around 350 instead of the documented 0-360 - clamp it ourselves.
  const suckbackInput = document.getElementById("suckbackAngle");
  suckbackInput.addEventListener("input", () => {
    if (suckbackInput.value === "") return;
    const v = Math.min(360, Math.max(0, parseFloat(suckbackInput.value) || 0));
    if (String(v) !== suckbackInput.value) suckbackInput.value = v;
  });
  document.querySelectorAll("#settingsSubContent .step-btn").forEach(btn => wireStepBtn(btn, false));
  loadSuckback();
}

async function loadSuckback() {
  const settingsRes = await fetch("/api/settings").then(r => r.json());
  document.getElementById("suckbackAngle").value = settingsRes.suckback;
}

async function saveSuckback() {
  const angle = parseFloat(document.getElementById("suckbackAngle").value) || 0;
  await postJSON("/api/settings/suckback", { angle });
}

document.getElementById("settingsBack").addEventListener("click", () => {
  settingsSub.classList.add("hidden");
  settingsGrid.classList.remove("hidden");
});

document.getElementById("settingsEsc").addEventListener("click", () => {
  showMainTab("dashboard");
});

// ---------- Clock ----------
function updateClock() {
  const now = new Date();
  const p = n => String(n).padStart(2, "0");
  document.getElementById("dateTime").textContent =
    `${now.getFullYear()}-${p(now.getMonth()+1)}-${p(now.getDate())} ${p(now.getHours())}:${p(now.getMinutes())}:${p(now.getSeconds())}`;
}
updateClock();
setInterval(updateClock, 1000);

// ---------- Elements ----------
const rotor = document.getElementById("rotor");
const dirArrow = document.getElementById("dirArrow");
const liquid = document.getElementById("liquid");
const meniscus = document.getElementById("meniscus");
const ripple1 = document.getElementById("ripple1");
const drop = document.getElementById("drop");
const flowDots = document.querySelectorAll(".fd");
const volReadout = document.getElementById("volReadout");
const rpmReadout = document.getElementById("rpmReadout");
const flowReadout = document.getElementById("flowReadout");
const statusBadge = document.getElementById("statusBadge");
const dirText = document.getElementById("dirText");
const warnBox = document.getElementById("warnBox");
const connDot = document.getElementById("connDot");
const connText = document.getElementById("connText");
const rpmSlider = document.getElementById("rpmSlider");
const rpmVal = document.getElementById("rpmVal");
const lockBanner = document.getElementById("lockBanner");
const startBtn = document.getElementById("startBtn");
const stopBtn = document.getElementById("stopBtn");
const dirBtn = document.getElementById("dirBtn");

const MAX_RPM = 400;
// Placeholder until /api/tubes + /api/settings load (see initTubeState below) -
// then this holds the full tube table and the actually-configured tube size,
// so switching tube in Configuration correctly updates flow calcs everywhere.
let TUBE_MAX_FLOW = { "16#": 190.80 };
let currentTube = "16#";
const tubeText = document.getElementById("tubeText");

async function initTubeState() {
  const [tubesRes, settingsRes] = await Promise.all([
    fetch("/api/tubes").then(r => r.json()),
    fetch("/api/settings").then(r => r.json()),
  ]);
  TUBE_MAX_FLOW = tubesRes.tubes;
  currentTube = settingsRes.tube;
  tubeText.textContent = currentTube;
  // restoreLastSession is defined further down (after Dispensing/Timing/
  // Calibration's own elements exist) but is safe to call from here - this
  // whole function only resumes running (past the await above) once the
  // rest of this script has already finished executing top to bottom, so
  // every element it touches is already declared by the time this runs.
  restoreLastSession(settingsRes);
}
initTubeState();
// Dashboard has no real "bottle full" concept - there's no sensor and no
// user-set capacity here. That only becomes meaningful in Dispensing, where
// the user sets a real target volume and the app tracks progress against it
// (see the old project's _run_dispense). The bottle animation below just
// shows accumulated volume on a fixed visual scale, with no false "nearing
// full" warning implying a threshold that doesn't actually exist yet.
const BOTTLE_VISUAL_SCALE = 20; // mL - purely for animating fill height, not a real capacity

let angle = 0, forward = true, dropPhase = 0, dropCycleLen = 45, rippleActive = false, rippleT = 0, t2 = 0;
let lastRunning = false;
let lastForward = null;

// ---------- Animation driven by real status ----------
// status arrives over the WebSocket only every 150ms, but this is called on
// every requestAnimationFrame tick (~60fps) so the motion is smooth instead
// of visibly jumping once per status update. stepScale normalizes each
// increment to "how many 150ms baseline-units" this frame's real elapsed
// time (dtMs) covers, so the average speed matches before - it's just spread
// across many small smooth steps instead of one big jump every 150ms.
function animateFrame(status, dtMs) {
  const stepScale = dtMs / 150;
  const rpm = status.rpm || 0;
  const running = status.running;
  const vol = status.volume_ml || 0;

  // Direction always mirrors what the pump reports back, not just our last
  // click - otherwise the animation can drift from the real motor (e.g. a
  // Reverse command that didn't actually take, or state left over from a
  // previous session).
  if (status.connected && typeof status.forward === "boolean") {
    forward = status.forward;
  }
  if (forward !== lastForward) {
    dirText.textContent = forward ? "CW · forward" : "CCW · reverse";
    // Reversing an SVG arc's direction of travel requires swapping BOTH the
    // start/end points AND the sweep-flag (last "0 1"/"0 0" before the end
    // coords) - swapping only the points (as this used to do) draws a
    // differently-shaped arc bulging the other way, not a mirrored arrow.
    dirArrow.setAttribute("d", forward ? "M 110 92 A 28 28 0 0 1 138 120" : "M 138 120 A 28 28 0 0 0 110 92");
    lastForward = forward;
  }

  if (running) {
    const dir = forward ? 1 : -1;
    angle = (angle + dir * rpm * 0.03 * stepScale) % 360;
    rotor.style.transform = `rotate(${angle}deg)`;

    t2 += stepScale;
    const speedFactor = Math.max(0.3, rpm / 150);

    // Forward and Reverse are BOTH fill operations here (two different
    // outlets/vessels - "this side or that side" - not a fill/drain pair),
    // so the vessel-fill animation (flow dots, drop falling in, ripple on
    // landing) is IDENTICAL for both directions. Only the rotor's spin
    // direction and the Direction readout above differ - that's real
    // physical state, not tied to fill vs. drain.
    flowDots.forEach((d, i) => { d.setAttribute("cy", 62 + ((t2 * speedFactor + i * 18) % 55)); d.style.opacity = 1; });
    dropCycleLen = Math.max(10, 45 / speedFactor);
    dropPhase += stepScale;
    const p = dropPhase % dropCycleLen;
    const frac = p / dropCycleLen;
    if (frac < 0.65) { drop.setAttribute("transform", `translate(0,0) scale(${0.3 + frac * 1.1})`); drop.style.opacity = 1; }
    else if (frac < 0.9) { const ff = (frac - 0.65) / 0.25; drop.setAttribute("transform", `translate(0,${ff * ff * 88}) scale(1.4)`); drop.style.opacity = 1; }
    else { drop.style.opacity = 0; if (p === Math.floor(dropCycleLen * 0.9)) { rippleActive = true; rippleT = 0; } }
  } else {
    flowDots.forEach(d => d.style.opacity = 0);
    drop.style.opacity = 0;
  }

  const pct = Math.min(1, vol / BOTTLE_VISUAL_SCALE);
  liquid.setAttribute("y", 171 - pct * 100);
  liquid.setAttribute("height", pct * 100);
  meniscus.setAttribute("opacity", vol > 0 ? 1 : 0);
  meniscus.setAttribute("d", `M247 ${171 - pct * 100} Q288 ${171 - pct * 100} 329 ${171 - pct * 100}`);

  if (rippleActive) {
    rippleT += stepScale;
    ripple1.setAttribute("r", 3 + rippleT * 1.4);
    ripple1.setAttribute("cy", 171 - pct * 100);
    ripple1.setAttribute("opacity", Math.max(0, 1 - rippleT / 10));
    if (rippleT > 10) rippleActive = false;
  }

  volReadout.innerHTML = `${vol.toFixed(2)} <span>mL</span>`;
  rpmReadout.innerHTML = `${rpm.toFixed(2)} <span>rpm</span>`;
  const flow = (TUBE_MAX_FLOW[currentTube] / MAX_RPM) * rpm;
  flowReadout.innerHTML = `${flow.toFixed(2)} <span>mL/min</span>`;

  // Keep the slider itself in sync with the REAL hardware speed, not just
  // whatever position it was last dragged to - otherwise (like in the
  // screenshot) the slider can sit at one value while Speed shows another.
  // Skipped while a user-initiated speed change is still in flight so it
  // doesn't fight an active drag.
  if (!rpmSendInFlight && rpmPending === null && performance.now() >= rpmSyncGraceUntil) {
    const rounded = Math.round(rpm);
    if (Number(rpmSlider.value) !== rounded) rpmSlider.value = rounded;
    rpmVal.textContent = rounded;
  }

  if (running !== lastRunning) {
    statusBadge.textContent = running ? "Running" : "Stopped";
    statusBadge.className = "badge " + (running ? "running" : "stopped");
    lastRunning = running;
  }
}

// ---------- WebSocket: live status from the backend ----------
// connDot/connText reflect whether the PUMP responded (status.connected),
// not just whether the browser reached our own local backend.
const cableDangerBanner = document.getElementById("cableDangerBanner");
function setConnPill(connected) {
  connDot.className = "dot " + (connected ? "online" : "offline");
  connText.textContent = connected ? "Connected" : "No pump";
  // Same signal drives the global disconnect alarm - visible on every
  // tab, not just Dashboard, since a pulled cable matters no matter what
  // page you're looking at. The backend has already stopped the motor
  // (best-effort) by the time this fires - see status_socket in app.py.
  cableDangerBanner.classList.toggle("hidden", connected);
}

let latestStatus = { rpm: 0, running: false, forward: true, volume_ml: 0, connected: false, lock: null };

// Only one page may drive the motor at a time (see backend motor_lock).
// Dashboard has no toggle of its own - it's simply disabled whenever
// Dispensing or Timing has claimed the lock via their own toggle.
function applyLockState(lock) {
  const controls = [rpmSlider, startBtn, stopBtn, dirBtn];
  if (lock) {
    lockBanner.classList.remove("hidden");
    lockBanner.textContent = `Locked by ${lock[0].toUpperCase() + lock.slice(1)} — turn off its toggle to use Dashboard.`;
    controls.forEach(c => c.disabled = true);
  } else {
    lockBanner.classList.add("hidden");
    controls.forEach(c => c.disabled = false);
  }
}

function connectWS() {
  const ws = new WebSocket(`ws://${location.host}/ws/status`);
  ws.onopen = () => { connText.textContent = "Connecting…"; };
  ws.onclose = () => {
    connDot.className = "dot offline";
    connText.textContent = "Disconnected";
    // The browser lost contact with the backend itself here (not just the
    // backend with the pump) - status updates (including any future
    // "reconnected" signal) can't arrive at all until the socket comes
    // back, so show the same alarm rather than silently going stale.
    cableDangerBanner.classList.remove("hidden");
    setTimeout(connectWS, 1500);
  };
  ws.onerror = () => ws.close();
  ws.onmessage = (ev) => {
    latestStatus = JSON.parse(ev.data);
    setConnPill(latestStatus.connected);
    applyLockState(latestStatus.lock);
    updateDispensingUI(latestStatus.dispensing);
    updateTimingUI(latestStatus.timing);
    updateCalibrationUI(latestStatus.calibration);
  };
}
connectWS();

// Renders at full display refresh rate (~60fps) using whatever the latest
// status snapshot is, instead of only redrawing when a new one arrives
// every 150ms - that's what made the motion look like it was stepping
// instead of running in real time.
let lastFrameTime = performance.now();
function renderLoop(now) {
  const dtMs = now - lastFrameTime;
  lastFrameTime = now;
  animateFrame(latestStatus, dtMs);
  requestAnimationFrame(renderLoop);
}
requestAnimationFrame(renderLoop);

// ---------- Controls: send actions to the backend ----------
// Every action goes through here so a blocked action (motor locked by
// Dispensing/Timing) surfaces as an alert instead of silently doing nothing.
async function postJSON(url, body) {
  const res = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  });
  const data = await res.json();
  if (data.ok === false && data.error) alert(data.error);
  return data;
}

// Dragging the slider fires "input" dozens of times a second, but each
// speed command is a real Modbus round-trip over a slow serial line.
// Firing one request per pixel of drag floods the pump faster than it can
// respond, so the displayed value falls behind what you're dragging to.
// Instead: only one request is ever in flight; while it's out, newer slider
// positions replace the pending one (stale ones are dropped), and as soon
// as the in-flight request finishes the latest pending value gets sent -
// so the pump always converges on wherever you actually left the slider.
let rpmSendInFlight = false;
let rpmPending = null;
// After a send completes, the WebSocket's next status tick can still be a
// stale reading from BEFORE the change took effect (it's on its own
// independent ~150ms timer) - syncing the slider to that immediately makes
// it visibly snap back to the old value for a moment before catching up.
// Skipping the sync for a short grace period gives the WebSocket time to
// deliver a genuinely fresh reading first.
let rpmSyncGraceUntil = 0;

function sendSpeed(rpm) {
  rpmSendInFlight = true;
  postJSON("/api/pump/speed", { rpm }).finally(() => {
    rpmSendInFlight = false;
    rpmSyncGraceUntil = performance.now() + 400;
    if (rpmPending !== null) {
      const next = rpmPending;
      rpmPending = null;
      sendSpeed(next);
    }
  });
}

rpmSlider.addEventListener("input", () => {
  rpmVal.textContent = rpmSlider.value;
  const rpm = parseFloat(rpmSlider.value);
  if (rpmSendInFlight) {
    rpmPending = rpm; // only the latest value survives, stale ones get dropped
  } else {
    sendSpeed(rpm);
  }
});

startBtn.addEventListener("click", () => postJSON("/api/pump/start"));
stopBtn.addEventListener("click", () => postJSON("/api/pump/stop"));

// Volume no longer auto-resets on every Start - only when explicitly asked,
// so it accumulates across multiple start/stop cycles until you clear it.
document.getElementById("volResetBtn").addEventListener("click", () => postJSON("/api/pump/reset_volume"));

dirBtn.addEventListener("click", () => {
  // Don't touch dirText/dirArrow/forward here - animateFrame() will update
  // them from the pump's own reported direction on the next status tick,
  // so the UI never shows a direction the motor didn't actually confirm.
  postJSON("/api/pump/direction", { forward: !forward });
});

// ---------- Dispensing ----------
// Gated by its own ON/OFF toggle: turning it ON claims the motor lock (and
// locks out Dashboard/Timing until it's turned back OFF).
const dispToggleBtn = document.getElementById("dispToggleBtn");
const dispVol = document.getElementById("dispVol");
const dispTime = document.getElementById("dispTime");
const dispPause = document.getElementById("dispPause");
const dispRepeat = document.getElementById("dispRepeat");
const dispRpmDisplay = document.getElementById("dispRpmDisplay");
const dispCalcMsg = document.getElementById("dispCalcMsg");
const dispProgBar = document.getElementById("dispProgBar");
const dispStatus = document.getElementById("dispStatus");
const dispCycleCounter = document.getElementById("dispCycleCounter");

function updateDispCalc() {
  const vol = parseFloat(dispVol.value) || 0;
  const tSec = parseFloat(dispTime.value) || 0;
  const maxFlow = TUBE_MAX_FLOW[currentTube];
  if (vol <= 0) return;
  if (tSec <= 0) {
    dispCalcMsg.textContent = "Enter Disp. Time to calculate RPM";
    dispCalcMsg.className = "calc-msg";
    dispRpmDisplay.textContent = "---";
    return;
  }
  const flowNeeded = (vol / tSec) * 60;
  const rpmNeeded = (flowNeeded / maxFlow) * MAX_RPM;
  if (rpmNeeded > MAX_RPM) {
    const minTime = (vol / maxFlow) * 60;
    dispCalcMsg.textContent = `Not possible — min time at ${MAX_RPM} RPM = ${minTime.toFixed(1)}s`;
    dispCalcMsg.className = "calc-msg error";
    dispRpmDisplay.textContent = "---";
  } else if (rpmNeeded < 1) {
    dispCalcMsg.textContent = "Time too long — RPM < 1, reduce time";
    dispCalcMsg.className = "calc-msg warn";
    dispRpmDisplay.textContent = "< 1";
  } else {
    const flow = (maxFlow / MAX_RPM) * rpmNeeded;
    dispCalcMsg.textContent = `Flow: ${flow.toFixed(3)} mL/min`;
    dispCalcMsg.className = "calc-msg ok";
    dispRpmDisplay.textContent = rpmNeeded.toFixed(0);
  }
}
[dispVol, dispTime].forEach(el => el.addEventListener("input", updateDispCalc));
updateDispCalc();

let dispensingOn = false;
// Local per-run choice, not synced from the pump like Dashboard's dirBtn -
// Dispensing doesn't drive the motor continuously, it just needs to know
// which way to run the NEXT dispense (and therefore which way suck-back
// should run: always the opposite of this).
let dispForward = true;
const dispDirBtn = document.getElementById("dispDirBtn");
const dispDirLabel = document.getElementById("dispDirLabel");
dispDirBtn.addEventListener("click", () => {
  dispForward = !dispForward;
  dispDirLabel.textContent = dispForward ? "Forward" : "Reverse";
});

dispToggleBtn.addEventListener("click", async () => {
  const data = await postJSON("/api/dispensing/toggle", { on: !dispensingOn });
  if (data.ok) {
    dispensingOn = data.toggle;
    dispToggleBtn.textContent = dispensingOn ? "ON" : "OFF";
    dispToggleBtn.className = "toggle-btn " + (dispensingOn ? "on" : "off");
  }
});

document.getElementById("dispStartBtn").addEventListener("click", () => {
  postJSON("/api/dispensing/start", {
    vol: parseFloat(dispVol.value),
    time: parseFloat(dispTime.value),
    pause: parseFloat(dispPause.value),
    repeat: parseInt(dispRepeat.value, 10),
    forward: dispForward,
  });
});

document.getElementById("dispStopBtn").addEventListener("click", () => {
  postJSON("/api/dispensing/stop");
});

function updateDispensingUI(d) {
  if (!d) return;
  dispensingOn = d.toggle;
  dispToggleBtn.textContent = dispensingOn ? "ON" : "OFF";
  dispToggleBtn.className = "toggle-btn " + (dispensingOn ? "on" : "off");
  dispProgBar.style.width = (d.pct || 0) + "%";
  dispStatus.textContent = d.status || "Ready";
  dispCycleCounter.textContent = `${d.cycle || 0} / ${d.total_cycles || 0}`;
}

// ---------- On-screen numeric keypad ----------
// Real HMI touchscreen panels don't reliably have a physical keyboard
// attached, so tapping a numeric field opens this instead of depending on
// the OS's own on-screen keyboard (not guaranteed to be enabled on every
// panel PC, and would visually collide with a custom UI anyway). Typing on
// an actual keyboard still works too, if one happens to be attached - see
// the keydown listener below. The field itself is untouched otherwise
// (still typable directly, native up/down spinner still works) - this is
// purely an additional way in, not a replacement for the old one.
const numpadOverlay = document.getElementById("numpadOverlay");
const numpadTitle = document.getElementById("numpadTitle");
const numpadReadout = document.getElementById("numpadReadout");
let numpadTarget = null; // the <input> currently being edited, if any
let numpadValue = "0";
let numpadFresh = true; // true = next digit press starts a new number instead of appending to the old one

function openNumpad(input, label) {
  numpadTarget = input;
  numpadValue = String(parseInt(input.value, 10) || 0);
  numpadFresh = true;
  numpadTitle.textContent = label;
  numpadReadout.textContent = numpadValue;
  numpadOverlay.classList.remove("hidden");
}

function closeNumpad() {
  numpadOverlay.classList.add("hidden");
  numpadTarget = null;
}

function numpadPressDigit(d) {
  if (numpadFresh) { numpadValue = ""; numpadFresh = false; }
  // Every field this feeds (H/M/S) tops out at 2 digits (23 or 59) - a 3rd
  // digit would just get clamped away the instant it left the keypad.
  if (numpadValue.length >= 2) return;
  numpadValue = (numpadValue === "0" ? "" : numpadValue) + d;
  numpadReadout.textContent = numpadValue || "0";
}

function numpadBackspace() {
  numpadValue = numpadValue.slice(0, -1);
  numpadReadout.textContent = numpadValue || "0";
}

function numpadClear() {
  numpadValue = "0";
  numpadFresh = true;
  numpadReadout.textContent = numpadValue;
}

function numpadConfirm() {
  if (!numpadTarget) return;
  const min = Number(numpadTarget.min), max = Number(numpadTarget.max);
  const v = Math.min(max, Math.max(min, parseInt(numpadValue, 10) || 0));
  numpadTarget.value = v;
  closeNumpad();
}

document.querySelectorAll(".numpad-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    const key = btn.dataset.key;
    if (key === "clear") numpadClear();
    else if (key === "back") numpadBackspace();
    else numpadPressDigit(key);
  });
});
document.getElementById("numpadOkBtn").addEventListener("click", numpadConfirm);
document.getElementById("numpadCancelBtn").addEventListener("click", closeNumpad);
numpadOverlay.addEventListener("click", (e) => {
  if (e.target === numpadOverlay) closeNumpad(); // backdrop click = cancel
});
document.addEventListener("keydown", (e) => {
  if (numpadOverlay.classList.contains("hidden")) return;
  if (e.key >= "0" && e.key <= "9") { numpadPressDigit(e.key); e.preventDefault(); }
  else if (e.key === "Backspace") { numpadBackspace(); e.preventDefault(); }
  else if (e.key === "Enter") { numpadConfirm(); e.preventDefault(); }
  else if (e.key === "Escape") { closeNumpad(); e.preventDefault(); }
});

// ---------- Timing ----------
// A wall-clock scheduler, not a countdown - Start/Stop fire at the actual
// clock time you set, matching the old project's Timing tab exactly.
const timingToggleBtn = document.getElementById("timingToggleBtn");
const timingStartEnBtn = document.getElementById("timingStartEnBtn");
const timingStopEnBtn = document.getElementById("timingStopEnBtn");
const timingStatusEl = document.getElementById("timingStatus");
const timingNow = document.getElementById("timingNow");

// The HTML min/max attributes on these only affect the little spinner
// arrows - typing directly (e.g. "277" for hours) bypasses them entirely,
// so nothing was actually stopping an out-of-range value from being sent.
// Clamping on "input" catches it the moment it's typed, not just on submit.
// This is a deliberate JS-side clamp rather than trusting the browser's own
// number-input min/max enforcement - that enforcement isn't consistent
// across webview engines, which is exactly what made Suck-Back's angle
// field (see renderSuckbackPanel) silently cap out early instead of
// allowing the full documented 0-360 range.
["timingStartH", "timingStartM", "timingStartS", "timingStopH", "timingStopM", "timingStopS"].forEach(id => {
  const el = document.getElementById(id);
  const min = Number(el.min), max = Number(el.max);
  el.addEventListener("input", () => {
    if (el.value === "") return;
    const v = Math.min(max, Math.max(min, parseInt(el.value, 10) || 0));
    if (String(v) !== el.value) el.value = v;
  });
});

// Tapping any Start/Stop H/M/S box opens the on-screen keypad above, with
// the title telling you which of the 6 fields you're actually setting -
// easy to lose track of otherwise, since Start and Stop each have their
// own H/M/S trio that look identical at a glance.
const TIMING_FIELD_LABELS = {
  timingStartH: "Start Time — Hours", timingStartM: "Start Time — Minutes", timingStartS: "Start Time — Seconds",
  timingStopH: "Stop Time — Hours", timingStopM: "Stop Time — Minutes", timingStopS: "Stop Time — Seconds",
};
["timingStartH", "timingStartM", "timingStartS", "timingStopH", "timingStopM", "timingStopS"].forEach(id => {
  document.getElementById(id).addEventListener("click", (e) => openNumpad(e.target, TIMING_FIELD_LABELS[id]));
});

// Small +/- stepper button helper - tapping is easier than typing on a
// touchscreen, but typing still works too. Currently only used by
// Suck-Back's angle field (see renderSuckbackPanel) with wrap=false, which
// stops dead at the boundary instead of rolling over, since an angle isn't
// a repeating clock face. Timing's H/M/S fields used to have these too,
// but were reverted to plain boxes per user feedback - the clamp-on-input
// logic above, plus the native up/down spinner that comes free with
// <input type="number">, is enough on its own for a clock face and takes
// less screen space.
function wireStepBtn(btn, wrap) {
  btn.addEventListener("click", () => {
    const input = document.getElementById(btn.dataset.target);
    if (!input) return;
    const min = Number(input.min), max = Number(input.max);
    const dir = Number(btn.dataset.dir);
    let v = (parseInt(input.value, 10) || 0) + dir;
    if (wrap) {
      if (v > max) v = min;
      if (v < min) v = max;
    } else {
      v = Math.min(max, Math.max(min, v));
    }
    input.value = v;
  });
}

let timingOn = false;
let timingStartEn = false;
let timingStopEn = false;
let timingForward = true;
const timingDirBtn = document.getElementById("timingDirBtn");
const timingDirLabel = document.getElementById("timingDirLabel");
timingDirBtn.addEventListener("click", () => {
  timingForward = !timingForward;
  timingDirLabel.textContent = timingForward ? "Forward" : "Reverse";
});

timingToggleBtn.addEventListener("click", async () => {
  const data = await postJSON("/api/timing/toggle", { on: !timingOn });
  if (data.ok) {
    timingOn = data.toggle;
    timingToggleBtn.textContent = timingOn ? "ON" : "OFF";
    timingToggleBtn.className = "toggle-btn " + (timingOn ? "on" : "off");
  }
});

timingStartEnBtn.addEventListener("click", () => {
  timingStartEn = !timingStartEn;
  timingStartEnBtn.textContent = timingStartEn ? "ON" : "OFF";
  timingStartEnBtn.className = "toggle-btn small " + (timingStartEn ? "on" : "off");
});
timingStopEnBtn.addEventListener("click", () => {
  timingStopEn = !timingStopEn;
  timingStopEnBtn.textContent = timingStopEn ? "ON" : "OFF";
  timingStopEnBtn.className = "toggle-btn small " + (timingStopEn ? "on" : "off");
});

document.getElementById("timingActivateBtn").addEventListener("click", () => {
  postJSON("/api/timing/activate", {
    start_enabled: timingStartEn,
    start_h: parseInt(document.getElementById("timingStartH").value, 10) || 0,
    start_m: parseInt(document.getElementById("timingStartM").value, 10) || 0,
    start_s: parseInt(document.getElementById("timingStartS").value, 10) || 0,
    start_freq: document.querySelector('input[name="startFreq"]:checked').value,
    stop_enabled: timingStopEn,
    stop_h: parseInt(document.getElementById("timingStopH").value, 10) || 0,
    stop_m: parseInt(document.getElementById("timingStopM").value, 10) || 0,
    stop_s: parseInt(document.getElementById("timingStopS").value, 10) || 0,
    stop_freq: document.querySelector('input[name="stopFreq"]:checked').value,
    rpm: Number(rpmSlider.value) || 60,
    forward: timingForward,
  });
});

document.getElementById("timingCancelBtn").addEventListener("click", () => {
  postJSON("/api/timing/cancel");
});

function updateTimingUI(t) {
  if (!t) return;
  timingOn = t.toggle;
  timingToggleBtn.textContent = timingOn ? "ON" : "OFF";
  timingToggleBtn.className = "toggle-btn " + (timingOn ? "on" : "off");
  timingStatusEl.textContent = t.status || "Timer not active";
}

setInterval(() => { timingNow.textContent = new Date().toLocaleTimeString("en-GB"); }, 1000);

// ---------- Common Mode ----------
// Saved presets only - clicking a row loads it into Dispensing and switches
// there, it doesn't run the motor from this page (matches the old project).
const recipeTbody = document.getElementById("recipeTbody");

async function loadRecipes() {
  const data = await fetch("/api/recipes").then(r => r.json());
  renderRecipes(data.recipes || []);
}

function renderRecipes(recipes) {
  recipeTbody.innerHTML = "";
  recipes.forEach((r, i) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${r.tube}</td><td>${r.vol}</td><td>${r.time}</td><td>${r.pause}</td>` +
      `<td>${r.repeat}</td><td>${r.speed}</td><td>${r.suckback}</td>` +
      `<td><button class="rec-del" data-idx="${i}" title="Delete">&times;</button></td>`;
    tr.addEventListener("click", (e) => {
      if (e.target.closest(".rec-del")) return;
      applyRecipe(r);
    });
    recipeTbody.appendChild(tr);
  });
  recipeTbody.querySelectorAll(".rec-del").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await fetch(`/api/recipes/${btn.dataset.idx}`, { method: "DELETE" });
      loadRecipes();
    });
  });
}

async function applyRecipe(r) {
  dispVol.value = r.vol;
  dispTime.value = r.time;
  dispPause.value = r.pause;
  dispRepeat.value = r.repeat;
  // Suck-back is a global setting (Settings -> Suck-Back), not a per-dispense
  // field, so applying a recipe updates it there rather than on this page.
  postJSON("/api/settings/suckback", { angle: r.suckback || 0 });
  // The recipe's saved tube must actually be applied (not just displayed) -
  // otherwise Required RPM gets calculated against whatever tube happens to
  // currently be selected, and the real dispense would run with the wrong
  // tube's flow characteristics entirely, silently ignoring what the recipe
  // was actually saved for.
  if (r.tube) {
    const result = await postJSON("/api/settings/tube", { tube: r.tube });
    if (result.ok) {
      currentTube = result.tube;
      tubeText.textContent = currentTube;
    }
  }
  updateDispCalc();
  showMainTab("dispensing");
}

document.getElementById("recAddBtn").addEventListener("click", async () => {
  await fetch("/api/recipes", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      tube: document.getElementById("recTube").value,
      vol: parseFloat(document.getElementById("recVol").value),
      time: parseFloat(document.getElementById("recTime").value),
      pause: parseFloat(document.getElementById("recPause").value),
      repeat: parseInt(document.getElementById("recRepeat").value, 10),
      speed: parseFloat(document.getElementById("recSpeed").value),
      suckback: parseFloat(document.getElementById("recSuckback").value),
    })
  });
  loadRecipes();
});

document.getElementById("recClearBtn").addEventListener("click", async () => {
  if (!confirm("Clear all saved programs?")) return;
  await fetch("/api/recipes/clear", { method: "POST" });
  loadRecipes();
});

loadRecipes();

// ---------- Calibration ----------
// No ON/OFF toggle here (unlike Dispensing/Timing) - Start Calibration Run
// just transiently claims the motor lock for the one run, matching the old
// project. Runs at whatever RPM the Dashboard slider is currently set to.
const calVol = document.getElementById("calVol");
const calActual = document.getElementById("calActual");
const calStatus = document.getElementById("calStatus");
const calFactor = document.getElementById("calFactor");

let calForward = true;
const calDirBtn = document.getElementById("calDirBtn");
const calDirLabel = document.getElementById("calDirLabel");
calDirBtn.addEventListener("click", () => {
  calForward = !calForward;
  calDirLabel.textContent = calForward ? "Forward" : "Reverse";
});

document.getElementById("calRunBtn").addEventListener("click", async () => {
  const data = await postJSON("/api/calibration/run", {
    vol: parseFloat(calVol.value),
    rpm: Number(rpmSlider.value) || 60,
    forward: calForward,
  });
  if (data.ok) {
    calActual.value = calVol.value; // starting guess, refined after measuring
  }
});

document.getElementById("calResetBtn").addEventListener("click", async () => {
  const data = await postJSON("/api/calibration/reset");
  if (data.ok) {
    calFactor.textContent = data.factor.toFixed(4);
    calActual.value = calVol.value;
  }
});

document.getElementById("calApplyBtn").addEventListener("click", async () => {
  const data = await postJSON("/api/calibration/apply", {
    target: parseFloat(calVol.value),
    actual: parseFloat(calActual.value),
  });
  if (data.ok) {
    calFactor.textContent = data.factor.toFixed(4);
  }
});

document.querySelectorAll(".adj-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    const delta = parseFloat(btn.dataset.delta);
    const v = Math.max(0.01, Math.round((parseFloat(calActual.value) + delta) * 100) / 100);
    calActual.value = v;
  });
});

function updateCalibrationUI(c) {
  if (!c) return;
  calStatus.textContent = c.status || "Run calibration to start";
  calFactor.textContent = (c.factor !== undefined ? c.factor : 1.0).toFixed(4);
}

// ---------- Restore last session's field values ----------
// Dispensing/Timing/Calibration's input fields (and the Dashboard RPM
// slider) used to reset to their hardcoded HTML defaults on every app
// restart, even though the actual device config (tube/suckback/
// calibration factor/COM port) already persisted correctly - closing and
// reopening the app meant re-typing whatever job was set up. Each value
// here is saved server-side (settings.json) at the moment it's actually
// USED - Dispensing Start, Timing Activate, Calibration Run/Apply, the RPM
// slider settling - see app.py - and restored once here, on load.
//
// Deliberately does NOT restore dispensingOn/timingOn (the master ON/OFF
// toggles that claim the motor lock) or any active/running state - those
// always start fresh/off, on purpose. Restoring a toggle as already-ON
// would let the motor lock get claimed - and for Timing, a schedule start
// firing - without the operator explicitly asking for it again this
// session, which is a safety issue, not a convenience. Start/Stop enabled
// (timingStartEn/timingStopEn) IS restored, since those alone can't move
// anything - only clicking Activate Timer afterward can, same as always.
function restoreLastSession(s) {
  dispVol.value = s.last_disp_vol;
  dispTime.value = s.last_disp_time;
  dispPause.value = s.last_disp_pause;
  dispRepeat.value = s.last_disp_repeat;
  dispForward = s.last_disp_forward;
  dispDirLabel.textContent = dispForward ? "Forward" : "Reverse";
  updateDispCalc(); // .value= doesn't fire "input", so the RPM preview needs a manual nudge

  document.getElementById("timingStartH").value = s.last_timing_start_h;
  document.getElementById("timingStartM").value = s.last_timing_start_m;
  document.getElementById("timingStartS").value = s.last_timing_start_s;
  document.getElementById("timingStopH").value = s.last_timing_stop_h;
  document.getElementById("timingStopM").value = s.last_timing_stop_m;
  document.getElementById("timingStopS").value = s.last_timing_stop_s;
  const startFreqEl = document.querySelector(`input[name="startFreq"][value="${s.last_timing_start_freq}"]`);
  if (startFreqEl) startFreqEl.checked = true;
  const stopFreqEl = document.querySelector(`input[name="stopFreq"][value="${s.last_timing_stop_freq}"]`);
  if (stopFreqEl) stopFreqEl.checked = true;
  timingForward = s.last_timing_forward;
  timingDirLabel.textContent = timingForward ? "Forward" : "Reverse";
  timingStartEn = s.last_timing_start_enabled;
  timingStartEnBtn.textContent = timingStartEn ? "ON" : "OFF";
  timingStartEnBtn.className = "toggle-btn small " + (timingStartEn ? "on" : "off");
  timingStopEn = s.last_timing_stop_enabled;
  timingStopEnBtn.textContent = timingStopEn ? "ON" : "OFF";
  timingStopEnBtn.className = "toggle-btn small " + (timingStopEn ? "on" : "off");

  calVol.value = s.last_cal_vol;
  calActual.value = s.last_cal_actual;
  calForward = s.last_cal_forward;
  calDirLabel.textContent = calForward ? "Forward" : "Reverse";

  const rpm = Math.round(s.last_rpm);
  rpmSlider.value = rpm;
  rpmVal.textContent = rpm;
}
