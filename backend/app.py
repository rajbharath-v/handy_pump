"""
app.py

The backend server. Three jobs:
1. Serve the frontend files (index.html, css, js) to the browser/pywebview window
2. Expose REST endpoints for actions (start, stop, set speed, set direction)
3. Push live pump status to the frontend over a WebSocket, so the mimic
   animation is driven by REAL data instead of guessed numbers

Run with: uvicorn app:app --reload  (during development)
"""

import asyncio
import base64
import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import serial.tools.list_ports
from pymodbus.client import ModbusSerialClient

from calculations import (
    calc_flow_rate, calc_run_time, calc_required_rpm,
    calc_suckback_time, calc_calibration_factor, TUBE_MAX_FLOW, MAX_RPM,
)
from sim_pump import SimPump
from modbus_pump import Pump, WORKING_MODE_TRANSFERRING

# pymodbus/pyserial log connection failures (e.g. "could not open port") to
# the console by default - our own code already handles these gracefully
# (returns connected: False, shows "No pump" in the UI), so this is just
# noise, not something a user needs to see raw. Errors we can't handle
# still surface through our own logic; this only quiets the library's own
# internal retry chatter.
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)

import sys

if getattr(sys, "frozen", False):
    # Running as a PyInstaller .exe - __file__ points inside a temporary
    # extraction folder that gets wiped on exit, so settings MUST live
    # somewhere persistent instead, or the client's COM port/tube/
    # calibration would silently reset every time they restart the app.
    BASE_DIR = Path(sys.executable).parent
    FRONTEND_DIR = Path(sys._MEIPASS) / "frontend"
    # Client-facing builds store settings machine-wide, in the standard
    # Windows location for exactly this - %ProgramData% - rather than next
    # to the .exe itself. Two real reasons, not just tidiness:
    #  1. If the client (or their IT) installs into a protected folder like
    #     Program Files, a normal user can't write there at all - every
    #     settings/calibration/recipe change would silently fail to save.
    #     %ProgramData% is always writable by a standard (non-admin) user.
    #  2. This app runs both on dedicated HMI panels (one account, always
    #     logged in) and on regular laptops (possibly several Windows
    #     accounts). COM port/calibration/recipes are properties of the
    #     physical pump on that bench, not of whichever person happens to
    #     be logged into Windows right now - %ProgramData% is machine-wide,
    #     so every account on that PC sees the same config. Per-user
    #     (%AppData%) would silently fork into separate configs per login,
    #     confusing on a shared panel PC.
    PROGRAM_DATA = Path(os.environ.get("PROGRAMDATA", str(BASE_DIR)))
    SETTINGS_DIR = PROGRAM_DATA / "Precision Pump Control"
    # Not named settings.json on purpose - see _encode_settings/_hide_file
    # below. An operator who stumbles onto "the config file" shouldn't be
    # able to just open it and change a number.
    SETTINGS_PATH = SETTINGS_DIR / "pump.dat"
    OBFUSCATE_SETTINGS = True
else:
    # Dev mode (python main.py) - unchanged: a plain, readable settings.json
    # sitting right next to the code, easy to inspect/edit while working on
    # the app itself.
    BASE_DIR = Path(__file__).parent
    FRONTEND_DIR = Path(__file__).parent.parent / "frontend"
    SETTINGS_DIR = BASE_DIR
    SETTINGS_PATH = BASE_DIR / "settings.json"
    OBFUSCATE_SETTINGS = False

app = FastAPI(title="Precision Pump Control")


DEFAULT_SETTINGS = {
    "simulate": False,
    "port": "",
    "baudrate": 9600,
    "parity": "E",
    "slave1": 1,
    "slave2": 2,
    "tube1": "16#",
    "tube2": "16#",
    "calib1": 1.0,
    "calib2": 1.0,
    "suckback1": 0.0,
    "suckback2": 0,
    "recipes": [],
    # Remembered so the app reopens showing whatever the operator was last
    # actually working with, instead of resetting Dispensing/Timing/
    # Calibration back to their hardcoded HTML defaults every launch (the
    # device config above - tube/suckback/calibration/COM port - already
    # persisted correctly; these fields didn't). Deliberately does NOT
    # include any ON/OFF toggle or active/running state - see the comments
    # where each of these gets written, in app.py, for why that's a safety
    # issue and not just a convenience.
    "last_disp_vol": 10.0,
    "last_disp_time": 30.0,
    "last_disp_pause": 1.0,
    "last_disp_repeat": 1,
    "last_disp_forward": True,
    "last_timing_start_h": 0,
    "last_timing_start_m": 0,
    "last_timing_start_s": 0,
    "last_timing_start_enabled": False,
    "last_timing_start_freq": "once",
    "last_timing_stop_h": 0,
    "last_timing_stop_m": 0,
    "last_timing_stop_s": 0,
    "last_timing_stop_enabled": False,
    "last_timing_stop_freq": "once",
    "last_timing_forward": True,
    "last_cal_vol": 10.0,
    "last_cal_actual": 10.0,
    "last_cal_forward": True,
    "last_rpm": 100,
}


def _hide_file(path: Path):
    """Best-effort: set the Windows Hidden attribute so the file doesn't
    turn up in a normal Explorer browse or an editor's Open dialog. Purely
    a deterrent, same spirit as the obfuscation below - "show hidden
    files" (or a more technical editor) still finds it, same as any hidden
    file on Windows. Wrapped in try/except since this is a nice-to-have
    that must never be able to crash a settings save."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        FILE_ATTRIBUTE_HIDDEN = 0x02
        ctypes.windll.kernel32.SetFileAttributesW(str(path), FILE_ATTRIBUTE_HIDDEN)
    except Exception:
        pass


def _encode_settings(data: dict) -> str:
    """Not encryption - the app has to be able to decode this on its own
    with no secret the client doesn't also receive, so this can't stop
    someone determined and technical (same limit as compiled code being
    hard to casually read - see BUILD_EXE.md). What this DOES stop: opening
    this file and seeing a clean, obviously-editable "calib1": 1.0 line."""
    raw = json.dumps(data, indent=2).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _decode_settings(text: str) -> dict:
    try:
        return json.loads(base64.b64decode(text.encode("ascii")))
    except Exception:
        # Not obfuscated (a dev-mode settings.json, or a build from before
        # this existed) - fall back to reading it as plain JSON rather than
        # failing to load a perfectly good file.
        return json.loads(text)


def _write_settings_file(data: dict):
    """Writes via a temp-file-then-atomic-replace swap, with a few retries
    on failure, instead of truncating pump.dat in place. Two real Windows
    causes this guards against: (1) antivirus/Defender briefly locking a
    just-written, just-hidden file in %ProgramData% while it scans it -
    very common for an unsigned .exe writing a hidden file there, and (2) a
    leftover/orphaned previous run of this app still holding the file open.
    Both show up as PermissionError: [Errno 13] and are transient - a short
    retry clears them without the user noticing. os.replace() is also
    atomic on Windows, so a crash or lock mid-write can never leave
    pump.dat half-written/corrupted. This function deliberately never lets
    an exception escape: a settings-save hiccup must not block whatever
    called it (e.g. Save & Reconnect still needs build_pump() to run and
    attempt the real hardware connection even if persisting the port to
    disk didn't succeed on the first try)."""
    SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    content = _encode_settings(data) if OBFUSCATE_SETTINGS else json.dumps(data, indent=2)
    tmp_path = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
    for attempt in range(5):
        try:
            with open(tmp_path, "w") as f:
                f.write(content)
            os.replace(tmp_path, SETTINGS_PATH)
            if OBFUSCATE_SETTINGS:
                _hide_file(SETTINGS_PATH)
            return
        except Exception as e:
            logging.warning("_write_settings_file(): attempt %d raised %r", attempt + 1, e)
            time.sleep(0.2)
    logging.exception("_write_settings_file(): giving up after 5 attempts - settings NOT saved this time")


def load_settings() -> dict:
    # First run on a new machine (or a fresh install) won't have a settings
    # file yet - create one with sane defaults instead of crashing, so the
    # app can still open and the person can configure their COM port from
    # the Settings page.
    if not SETTINGS_PATH.exists():
        _write_settings_file(DEFAULT_SETTINGS)
        return dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH) as f:
            text = f.read()
        return _decode_settings(text)
    except Exception:
        # Corrupt, or hand-edited beyond repair - start clean rather than
        # crash the whole app on launch.
        return dict(DEFAULT_SETTINGS)


settings = load_settings()


def save_settings():
    _write_settings_file(settings)


# --- Pump setup -------------------------------------------------------
# simulate=true in settings.json means: use the fake pump (SimPump),
# no serial hardware needed. Flip to false once your IFD6500 + pump
# are connected and modbus_pump.Pump is wired in the same way.
# build_pump() is also called from the /api/settings/port endpoint below,
# so the COM port can be changed (it isn't fixed - Windows reassigns it
# every time the adapter is unplugged/replugged) without restarting the app.
client = None


def build_pump():
    global client
    if client is not None:
        client.close()
    logging.info(
        "build_pump(): simulate=%r port=%r baudrate=%r parity=%r",
        settings.get("simulate"), settings.get("port"),
        settings.get("baudrate"), settings.get("parity"),
    )
    if settings.get("simulate", True):
        logging.info("build_pump(): simulate=True -> using SimPump, not real hardware")
        return SimPump(slave_id=settings.get("slave1", 1))
    # Per the manufacturer's protocol doc, baud rate is one of only 4 fixed
    # options (1200/2400/4800/9600), set on the driver board via DIP switches
    # we don't have the legend for - so it's a setting.json value the
    # Communication panel can cycle through rather than a hardcoded guess.
    client = ModbusSerialClient(
        port=settings.get("port", ""), baudrate=settings.get("baudrate", 9600),
        parity=settings.get("parity", "E"),
        # A real reply at 9600 baud takes well under 100ms - 1s only matters
        # when there's NO reply at all, and 3 retries at that length is what
        # made Stop/Start feel slow (up to ~3s in the worst case). Shortening
        # this doesn't cost anything on the happy path (first attempt still
        # returns as soon as a real reply arrives) - it only speeds up how
        # fast a genuinely failed attempt gives up and retries.
        stopbits=1, bytesize=8, timeout=0.25,
    )
    # Logged (not printed - see main.py's logging setup for why) and
    # defensively wrapped: an uncaught exception here used to propagate all
    # the way up through `pump = build_pump()` at module level, killing the
    # whole backend thread before uvicorn ever started - completely
    # invisible with no console attached.
    try:
        connect_result = client.connect()
    except Exception:
        logging.exception("build_pump(): client.connect() raised")
        connect_result = False
    logging.info("build_pump(): client.connect() returned %r", connect_result)
    try:
        import serial.tools.list_ports
        ports = [p.device for p in serial.tools.list_ports.comports()]
        logging.info("build_pump(): pyserial sees these ports: %r", ports)
    except Exception:
        logging.exception("build_pump(): pyserial port listing FAILED")
    new_pump = Pump(client, settings.get("slave1", 1))
    # Dashboard's manual RPM slider needs "Transferring" mode - the pump can
    # come up in "Dispensing" mode (e.g. left over from a previous session
    # or its factory default), which silently rejects direct speed writes.
    mode_ok = new_pump.set_working_mode(WORKING_MODE_TRANSFERRING)
    logging.info("build_pump(): set_working_mode(TRANSFERRING) -> %r", mode_ok)
    return new_pump


pump = build_pump()

# Tracks accumulated dispensed volume for the dashboard readout.
# In a real dispense cycle this gets reset to 0 at the start of each run.
# "connected" mirrors the pump's live connection state (updated every
# websocket tick, see status_socket below) so any background loop
# (Dispensing/Timing/Calibration) can cheaply check "are we still in
# contact with the pump?" on every tick of ITS OWN loop without making an
# extra Modbus round-trip just to ask - the websocket is already polling
# that continuously anyway.
state = {"volume_ml": 0.0, "tube": settings.get("tube1", "16#"), "connected": True}

# --- Motor lock ---------------------------------------------------------
# Only one "page" may drive the motor at a time. Dashboard only works when
# nothing holds the lock; Dispensing/Timing must have their own toggle ON
# (which claims the lock) before they're allowed to move the motor at all.
# Turning a toggle off releases the lock back to Dashboard and stops the motor.
motor_lock = {"owner": None}  # None | "dispensing" | "timing"


def lock_error(owner: str) -> str:
    return f"Turn off {owner.title()} first."


# --- Dispensing state ----------------------------------------------------
dispense_state = {
    "toggle": False,
    "running": False,
    "cycle": 0,
    "total_cycles": 0,
    "status": "Ready",
    "pct": 0.0,
    # Set by status_socket the instant it notices the pump has gone
    # unreachable WHILE a dispense is actually running - the run() loop
    # below checks this every 50ms tick and bails out immediately instead
    # of blindly finishing its timed window and reporting "Complete"
    # against a motor it can no longer see or control.
    "connection_lost": False,
}
dispense_stop_event = threading.Event()
dispensing_thread = None  # the currently-active run() thread, if any


def _stop_dispense_cycle():
    dispense_stop_event.set()
    pump.stop()
    dispense_state["running"] = False
    dispense_state["status"] = "Stopped"


# --- Timing state ----------------------------------------------------------
timing_state = {
    "toggle": False,
    "active": False,
    "status": "Timer not active",
    # True only for the stretch between the Start time actually firing and
    # the Stop time firing (or the schedule finishing) - i.e. the motor is
    # ACTUALLY spinning because of this timer right now, as opposed to just
    # sitting there waiting for a future Start time. Deliberately separate
    # from "active" (which covers the whole waiting+running+daily-repeat
    # lifetime) - see the comment in status_socket for why this distinction
    # matters for not cancelling a schedule that hasn't started yet.
    "running": False,
    "connection_lost": False,
}
timing_stop_event = threading.Event()
timing_watch_thread = None  # the currently-active watch() thread, if any


def _cancel_timing():
    timing_stop_event.set()
    if timing_watch_thread is not None:
        timing_watch_thread.join(timeout=1.0)
    timing_state["active"] = False
    timing_state["status"] = "Timer cancelled."
    timing_state["running"] = False

# --- Calibration state -------------------------------------------------------
# Unlike Dispensing/Timing there's no persistent ON/OFF toggle here (matches
# the old project) - Start Calibration Run just transiently claims the motor
# lock for the duration of that one run, then releases it automatically.
calib_state = {
    "running": False,
    "status": "Run calibration to start",
    "connection_lost": False,
}


# --- REST models --------------------------------------------------------
class SpeedRequest(BaseModel):
    rpm: float


class DirectionRequest(BaseModel):
    forward: bool


class PortRequest(BaseModel):
    port: str


class CommRequest(BaseModel):
    port: str
    baudrate: int
    parity: str  # "E" or "O"
    slave: int = 1


class ToggleRequest(BaseModel):
    on: bool


class TubeRequest(BaseModel):
    tube: str


class DispenseRequest(BaseModel):
    vol: float
    time: float
    pause: float = 1.0
    repeat: int = 1
    forward: bool = True


class SuckbackRequest(BaseModel):
    angle: float


class TimingRequest(BaseModel):
    # Bounded so a value like 277 (a real bug seen in testing - the HTML
    # min/max attributes only affect the spinner arrows, not direct typing,
    # so nothing was actually stopping an out-of-range hour from being sent)
    # gets rejected outright by FastAPI instead of silently accepted as a
    # target time that can never actually occur.
    start_enabled: bool
    start_h: int = Field(0, ge=0, le=23)
    start_m: int = Field(0, ge=0, le=59)
    start_s: int = Field(0, ge=0, le=59)
    start_freq: str = "once"  # "once" or "daily"
    stop_enabled: bool
    stop_h: int = Field(0, ge=0, le=23)
    stop_m: int = Field(0, ge=0, le=59)
    stop_s: int = Field(0, ge=0, le=59)
    stop_freq: str = "once"
    rpm: float = 60
    forward: bool = True


class RecipeRequest(BaseModel):
    tube: str
    vol: float
    time: float
    pause: float = 1.0
    repeat: int = 1
    speed: float = 60.0
    suckback: float = 0.0


class CalibrateRunRequest(BaseModel):
    vol: float
    rpm: float
    forward: bool = True


class CalibrateApplyRequest(BaseModel):
    target: float
    actual: float


# --- REST endpoints ------------------------------------------------------
# Dashboard only gets to touch the motor when nothing else has claimed it -
# see motor_lock above.
@app.post("/api/pump/start")
def start_pump():
    if motor_lock["owner"] is not None:
        return {"ok": False, "error": lock_error(motor_lock["owner"])}
    status = pump.read_status()
    if not status.get("connected"):
        return {"ok": False, "error": "Pump is not connected. Check the cable and try again."}
    ok = pump.start()
    return {"ok": ok}


@app.post("/api/pump/reset_volume")
def reset_volume():
    state["volume_ml"] = 0.0
    return {"ok": True}


@app.post("/api/pump/stop")
def stop_pump():
    ok = pump.stop()
    return {"ok": ok}


@app.post("/api/pump/speed")
def set_speed(req: SpeedRequest):
    if motor_lock["owner"] is not None:
        return {"ok": False, "error": lock_error(motor_lock["owner"])}
    status = pump.read_status()
    if not status.get("connected"):
        return {"ok": False, "error": "Pump is not connected. Check the cable and try again."}
    rpm = max(0.0, min(MAX_RPM, req.rpm))  # clamp to safe range
    ok = pump.set_speed(rpm)
    settings["last_rpm"] = rpm
    save_settings()
    return {"ok": ok, "rpm": rpm}


@app.post("/api/pump/direction")
def set_direction(req: DirectionRequest):
    if motor_lock["owner"] is not None:
        return {"ok": False, "error": lock_error(motor_lock["owner"])}
    status = pump.read_status()
    if not status.get("connected"):
        return {"ok": False, "error": "Pump is not connected. Check the cable and try again."}
    ok = pump.set_direction(req.forward)
    return {"ok": ok}


@app.get("/api/calc/flow_rate")
def get_flow_rate(tube: str, rpm: float):
    # calc_flow_rate does an unguarded TUBE_MAX_FLOW[tube] lookup - an
    # unknown tube here would otherwise raise an unhandled KeyError (a
    # generic 500) instead of a clean, informative error. Not currently
    # reachable from the frontend (Dispensing computes this client-side
    # instead of calling this endpoint), but it's still exposed and worth
    # guarding like every other tube-accepting endpoint already is.
    if tube not in TUBE_MAX_FLOW:
        return {"error": f"Unknown tube size: {tube}"}
    return {"flow_rate_ml_min": round(calc_flow_rate(tube, rpm), 4)}


@app.get("/api/calc/required_rpm")
def get_required_rpm(tube: str, volume_ml: float, seconds: float):
    if tube not in TUBE_MAX_FLOW:
        return {"error": f"Unknown tube size: {tube}"}
    if seconds <= 0:
        return {"error": "seconds must be greater than 0"}
    rpm = calc_required_rpm(tube, volume_ml, seconds)
    return {"required_rpm": round(rpm, 2), "achievable": rpm <= MAX_RPM}


@app.get("/api/tubes")
def get_tubes():
    return {"tubes": TUBE_MAX_FLOW, "max_rpm": MAX_RPM}


@app.post("/api/settings/tube")
def set_tube(req: TubeRequest):
    if req.tube not in TUBE_MAX_FLOW:
        return {"ok": False, "error": f"Unknown tube size: {req.tube}"}
    state["tube"] = req.tube
    settings["tube1"] = req.tube
    save_settings()
    return {"ok": True, "tube": req.tube}


@app.post("/api/settings/suckback")
def set_suckback(req: SuckbackRequest):
    angle = max(0.0, min(360.0, req.angle))
    settings["suckback1"] = angle
    save_settings()
    return {"ok": True, "angle": angle}


@app.get("/api/settings")
def get_settings():
    return {
        "port": settings.get("port"),
        "simulate": settings.get("simulate", True),
        "baudrate": settings.get("baudrate", 9600),
        "parity": settings.get("parity", "E"),
        "tube": state["tube"],
        "suckback": settings.get("suckback1", 0.0),
        # Last-used values, restored into the UI on load - see
        # restoreLastSession() in app.js. Falls back to DEFAULT_SETTINGS'
        # own values via .get() so an existing settings.json saved before
        # this feature existed still returns something sane instead of null.
        "last_disp_vol": settings.get("last_disp_vol", 10.0),
        "last_disp_time": settings.get("last_disp_time", 30.0),
        "last_disp_pause": settings.get("last_disp_pause", 1.0),
        "last_disp_repeat": settings.get("last_disp_repeat", 1),
        "last_disp_forward": settings.get("last_disp_forward", True),
        "last_timing_start_h": settings.get("last_timing_start_h", 0),
        "last_timing_start_m": settings.get("last_timing_start_m", 0),
        "last_timing_start_s": settings.get("last_timing_start_s", 0),
        "last_timing_start_enabled": settings.get("last_timing_start_enabled", False),
        "last_timing_start_freq": settings.get("last_timing_start_freq", "once"),
        "last_timing_stop_h": settings.get("last_timing_stop_h", 0),
        "last_timing_stop_m": settings.get("last_timing_stop_m", 0),
        "last_timing_stop_s": settings.get("last_timing_stop_s", 0),
        "last_timing_stop_enabled": settings.get("last_timing_stop_enabled", False),
        "last_timing_stop_freq": settings.get("last_timing_stop_freq", "once"),
        "last_timing_forward": settings.get("last_timing_forward", True),
        "last_cal_vol": settings.get("last_cal_vol", 10.0),
        "last_cal_actual": settings.get("last_cal_actual", 10.0),
        "last_cal_forward": settings.get("last_cal_forward", True),
        "last_rpm": settings.get("last_rpm", 100),
    }


@app.get("/api/ports")
def list_ports():
    # Windows reassigns COM numbers whenever the adapter is unplugged/replugged,
    # so this is scanned live instead of trusting whatever was saved before.
    return {"ports": [{"device": p.device, "description": p.description} for p in serial.tools.list_ports.comports()]}


@app.get("/api/pump/check")
def check_connection():
    return pump.read_status()


@app.post("/api/settings/port")
def set_port(req: PortRequest):
    global pump
    settings["port"] = req.port
    settings["simulate"] = False
    save_settings()
    pump = build_pump()
    return pump.read_status()


@app.post("/api/settings/comm")
def set_comm(req: CommRequest):
    global pump
    settings["port"] = req.port
    settings["baudrate"] = req.baudrate
    settings["parity"] = req.parity
    settings["slave1"] = req.slave
    settings["simulate"] = False
    save_settings()
    pump = build_pump()
    return pump.read_status()


# --- Dispensing -----------------------------------------------------------
@app.post("/api/dispensing/toggle")
def dispensing_toggle(req: ToggleRequest):
    if req.on:
        if motor_lock["owner"] not in (None, "dispensing"):
            return {"ok": False, "error": lock_error(motor_lock["owner"])}
        motor_lock["owner"] = "dispensing"
        dispense_state["toggle"] = True
    else:
        _stop_dispense_cycle()
        dispense_state["toggle"] = False
        if motor_lock["owner"] == "dispensing":
            motor_lock["owner"] = None
    return {"ok": True, "toggle": dispense_state["toggle"]}


@app.post("/api/dispensing/start")
def dispensing_start(req: DispenseRequest):
    if motor_lock["owner"] != "dispensing":
        return {"ok": False, "error": "Turn on the Dispensing toggle first."}
    if dispense_state["running"]:
        return {"ok": False, "error": "A dispense cycle is already running."}
    if req.vol <= 0 or req.time <= 0 or req.repeat < 1:
        return {"ok": False, "error": "Volume, time and repeat must be greater than 0."}
    status = pump.read_status()
    if not status.get("connected"):
        return {"ok": False, "error": "Pump is not connected. Check the cable and try again."}
    tube = state["tube"]
    rpm = calc_required_rpm(tube, req.vol, req.time)
    if rpm < 1 or rpm > MAX_RPM:
        return {"ok": False, "error": f"Not achievable: needs {rpm:.0f} RPM (max {MAX_RPM})."}
    rpm = round(rpm, 1)
    print(f"[TIMING] req.vol={req.vol}  req.time={req.time}  rpm={rpm}")

    # Remember this as "last used" now that it's passed every validation
    # check above and is actually about to run - not on every keystroke
    # while the operator is still typing, and not for a rejected attempt.
    settings["last_disp_vol"] = req.vol
    settings["last_disp_time"] = req.time
    settings["last_disp_pause"] = req.pause
    settings["last_disp_repeat"] = req.repeat
    settings["last_disp_forward"] = req.forward
    save_settings()

    global dispensing_thread
    # Wait out any PREVIOUS run() thread before starting a new one - the
    # "already running" check above only looks at dispense_state["running"],
    # which _stop_dispense_cycle() sets to False SYNCHRONOUSLY the moment
    # Stop is clicked, even though the background thread itself can still
    # be a few milliseconds from actually exiting (finishing its current
    # sleep tick, calling stop_fast_then_verify(), etc.). Without this, a
    # fast Stop-then-Start could start a SECOND run() thread while the
    # first was still tailing off, and both would be issuing set_speed/
    # set_direction/start/stop calls against the same pump at once - same
    # class of bug the Timing side already guards against for its own
    # watch() thread (see timing_activate above).
    if dispensing_thread is not None and dispensing_thread.is_alive():
        dispensing_thread.join(timeout=1.0)

    dispense_stop_event.clear()
    dispense_state.update({
        "running": True, "cycle": 0, "total_cycles": req.repeat,
        "status": "Starting...", "pct": 0.0, "connection_lost": False,
    })

    def run():
        try:
            pump.stop()
            time.sleep(0.05)
            for cycle in range(req.repeat):
                if dispense_stop_event.is_set() or dispense_state["connection_lost"]:
                    break
                # Reset the Dashboard's vessel back to empty at the START of
                # EVERY cycle (including the first), not just once for the
                # whole dispense - otherwise, with repeat > 1, volume_ml just
                # kept accumulating across cycles, so the mimic bottle filled
                # up once, hit its visual cap, and sat there "full" for every
                # remaining cycle instead of showing a distinct fill for
                # each one. This only affects the Dashboard's LIVE view of a
                # Dispensing run - manual Dashboard Start/Stop is untouched
                # and still accumulates until you explicitly hit the reset
                # button, since that's a different, deliberate behavior.
                state["volume_ml"] = 0.0
                dispense_state["cycle"] = cycle + 1
                dispense_state["status"] = f"Dispensing {req.vol:.2f} mL..."
                # Use the user's ORIGINAL entered time directly, not
                # calc_run_time(tube, rpm, vol) recomputed from rpm - rpm was
                # rounded to 1 decimal just above, and recomputing run time
                # from that rounded rpm reintroduces drift the rpm calculation
                # had already cancelled out (this is exactly how the old
                # project avoids it too - see run_time_override there).
                # Calibration factor stretches/shrinks the run time to correct
                # for the pump over/under-delivering vs the theoretical flow
                # rate - see /api/calibration/apply. >1 means it under-delivers
                # and needs to run longer to hit the real target volume.
                run_t = req.time * settings.get("calib1", 1.0)
                print(f"[TIMING] run_t={run_t:.3f}")
                _t0 = time.time()
                pump.set_speed(rpm)
                _t1 = time.time()
                pump.set_direction(req.forward) # forward = dispense
                _t2 = time.time()
                # Start the clock BEFORE calling start(), not after - the
                # write goes out and the motor very likely begins moving
                # near the start of this call, but start() now waits up to
                # ~0.6-0.7s to CONFIRM it via read-back. That confirmation
                # time was being silently excluded from run_t entirely,
                # causing short dispenses to under-count real motor runtime
                # by that same ~0.6-0.7s every time (confirmed: consistent
                # ~1.3s overshoot in volume at 300/400 RPM, invisible at
                # 100/200 RPM where it's a smaller fraction of the total).
                start_t = time.time()
                target_stop_time = start_t + run_t
                started_ok = pump.start()  # now verified via read-back, see modbus_pump.py
                _t3 = time.time()
                print(f"[TIMING] set_speed={_t1-_t0:.3f}s  set_direction={_t2-_t1:.3f}s  "
                      f"start()={_t3-_t2:.3f}s  pre-loop total={_t3-_t0:.3f}s")
                while started_ok:
                    if dispense_stop_event.is_set():
                        break
                    # status_socket sets this the instant it notices the
                    # pump has gone unreachable (see its comment) - checked
                    # here every 50ms tick, for free, with no extra Modbus
                    # traffic of our own. If the wire/adapter gets
                    # disconnected mid-run, blindly finishing the timed
                    # window and reporting "Complete" would be a lie - we'd
                    # have no way to know if the motor is even still
                    # spinning, in which direction, or whether stop() below
                    # will ever reach it.
                    if dispense_state["connection_lost"]:
                        break
                    elapsed = time.time() - start_t
                    if time.time() >= target_stop_time:
                        break
                    dispense_state["pct"] = min(100, (elapsed / run_t) * 100) if run_t > 0 else 100
                    time.sleep(0.05)
                pump.stop_fast_then_verify()  # the ONE stop call, right here after the loop
                print(f"[TIMING] stop() call took={pump.last_stop_latency:.3f}s")
                # Suck-back angle is a global setting (like calibration factor),
                # configured once in Settings -> Suck-Back, not re-entered per
                # dispense - matches the old project and the real controller.
                suckback_angle = settings.get("suckback1", 0.0)
                is_last_cycle = (cycle == req.repeat - 1)
                if suckback_angle > 0 and rpm > 0 and started_ok and not dispense_state["connection_lost"] and is_last_cycle:
                    # Deliberately slow, fixed RPM for suck-back, not the
                    # dispense's own (possibly much higher) rpm. At high RPM
                    # the intended angle can be physically SMALLER than the
                    # unavoidable ~150-300ms of RS485 transaction overhead
                    # needed just to issue the reversal - e.g. 45 degrees at
                    # 400 RPM is only ~19ms, less than a single settle gap
                    # alone. A slow suckback speed makes the same angle take
                    # proportionally longer, giving real headroom for the
                    # timing to be accurate regardless of what angle is set.
                    SUCKBACK_RPM = 25.0
                    pump.set_speed(SUCKBACK_RPM)
                    # Suck-back reverses relative to whatever direction THIS
                    # dispense actually ran in - not a hardcoded direction.
                    # If the dispense ran reverse, suck-back must run forward
                    # to pull liquid back the same way, and vice versa.
                    pump.set_direction(not req.forward)
                    reversal_start = time.time()
                    if pump.start_fast():
                        live_status = pump.read_status()
                        actual_rpm = live_status.get("rpm") or SUCKBACK_RPM
                        target = calc_suckback_time(suckback_angle, actual_rpm)
                        already_elapsed = time.time() - reversal_start
                        sb_time = max(0.0, target - already_elapsed)
                        time.sleep(sb_time)
                    pump.stop_fast_then_verify()
                    pump.set_direction(req.forward)

                # NOTE: state["volume_ml"] is NOT incremented here. The
                # WebSocket loop already accumulates it continuously in
                # real-time (flow * dt) for as long as status["running"] is
                # true, which covers this entire cycle regardless of which
                # page is driving the motor - adding req.vol here on top of
                # that was double-counting every completed cycle, roughly
                # doubling the Dashboard's Volume readout after any dispense.
                if not dispense_stop_event.is_set() and not dispense_state["connection_lost"]:
                    dispense_state["pct"] = 100

                if cycle < req.repeat - 1 and not dispense_stop_event.is_set() and not dispense_state["connection_lost"]:
                    dispense_state["status"] = f"Pausing {req.pause:.1f}s..."
                    # A single blocking time.sleep(req.pause) here meant
                    # Stop - and now a lost connection - couldn't take
                    # effect until the WHOLE pause elapsed (e.g. a 10s pause
                    # made Stop feel unresponsive for up to 10s). Polling in
                    # small ticks instead makes both react within ~50ms,
                    # same responsiveness as the run-time loop above.
                    pause_until = time.time() + req.pause
                    while time.time() < pause_until:
                        if dispense_stop_event.is_set() or dispense_state["connection_lost"]:
                            break
                        time.sleep(0.05)
        finally:
            dispense_state["running"] = False
            dispense_state["status"] = (
                "Lost connection to pump - stopped." if dispense_state["connection_lost"]
                else "Stopped by user." if dispense_stop_event.is_set()
                else f"Complete - {req.repeat} cycle(s) done."
            )

    dispensing_thread = threading.Thread(target=run, daemon=True)
    dispensing_thread.start()
    return {"ok": True, "rpm": rpm}


@app.post("/api/dispensing/stop")
def dispensing_stop():
    _stop_dispense_cycle()
    return {"ok": True}


# --- Timing -----------------------------------------------------------------
@app.post("/api/timing/toggle")
def timing_toggle(req: ToggleRequest):
    if req.on:
        if motor_lock["owner"] not in (None, "timing"):
            return {"ok": False, "error": lock_error(motor_lock["owner"])}
        motor_lock["owner"] = "timing"
        timing_state["toggle"] = True
    else:
        _cancel_timing()
        pump.stop()
        timing_state["toggle"] = False
        if motor_lock["owner"] == "timing":
            motor_lock["owner"] = None
    return {"ok": True, "toggle": timing_state["toggle"]}


@app.post("/api/timing/activate")
def timing_activate(req: TimingRequest):
    status = pump.read_status()
    if not status.get("connected"):
        return {"ok": False, "error": "Pump is not connected. Check the cable and try again."}
    if motor_lock["owner"] != "timing":
        return {"ok": False, "error": "Turn on the Timing toggle first."}
    if timing_state.get("active"):
        return {"ok": False, "error": "A timer is already active. Cancel it first before setting a new one."}
    if not req.start_enabled and not req.stop_enabled:
        return {"ok": False, "error": "Enable at least one of Start/Stop."}
    
    # When both are set, Stop must be chronologically after Start - without
    # this, a Stop time earlier in the day than Start would fire immediately
    # (or never meaningfully constrain the run), matching the old project's
    # same check.
    if req.start_enabled and req.stop_enabled:
        start_s = req.start_h * 3600 + req.start_m * 60 + req.start_s
        stop_s = req.stop_h * 3600 + req.stop_m * 60 + req.stop_s
        if stop_s <= start_s:
            return {"ok": False, "error": "Stop time must be after Start time."}

    global timing_watch_thread
    # Stop and fully wait out any PREVIOUS watch() thread before starting a
    # new one - without this, clicking Activate more than once left every
    # earlier thread running forever in the background (they all share
    # timing_stop_event, and clear() doesn't kill anything, it just resets a
    # flag). N clicks meant N independent watchers all firing set_speed/
    # set_direction/start/stop at their own scheduled moment, landing at
    # slightly different real times due to thread scheduling jitter - which
    # looked exactly like the motor randomly blipping stop/start N times.
    timing_stop_event.set()
    if timing_watch_thread is not None:
        timing_watch_thread.join(timeout=1.0)

    timing_stop_event.clear()
    timing_state["active"] = True
    timing_state["status"] = "Active"
    timing_state["running"] = False
    timing_state["connection_lost"] = False
    # Dashboard/Calibration both clamp their RPM to [0, MAX_RPM] before it
    # ever reaches the pump - TimingRequest.rpm had no such guard, so a
    # value outside that range (unreachable from the normal UI, since the
    # Dashboard slider it's read from is physically bounded, but not from a
    # direct API call) would have gone straight to set_speed() unclamped.
    safe_rpm = max(0.0, min(MAX_RPM, req.rpm))

    # Remember this schedule as "last used" - it's passed every validation
    # check above and is actually being activated now, not rejected.
    # Deliberately does NOT save timing_state["toggle"]/"active" - only the
    # field VALUES. Restoring those as already-ON on the next launch would
    # let a schedule start firing again with nobody having pressed Activate
    # for it this session, which is a safety issue, not a convenience.
    settings["last_timing_start_h"] = req.start_h
    settings["last_timing_start_m"] = req.start_m
    settings["last_timing_start_s"] = req.start_s
    settings["last_timing_start_enabled"] = req.start_enabled
    settings["last_timing_start_freq"] = req.start_freq
    settings["last_timing_stop_h"] = req.stop_h
    settings["last_timing_stop_m"] = req.stop_m
    settings["last_timing_stop_s"] = req.stop_s
    settings["last_timing_stop_enabled"] = req.stop_enabled
    settings["last_timing_stop_freq"] = req.stop_freq
    settings["last_timing_forward"] = req.forward
    save_settings()

    start_fired = [None]
    stop_fired = [None]

    def in_window(h, m, s):
        now = datetime.now()
        now_s = now.hour * 3600 + now.minute * 60 + now.second
        tgt_s = h * 3600 + m * 60 + s
        return abs(now_s - tgt_s) <= 1

    def finish():
        # A "once" schedule that's fired is done - release the lock (and
        # turn the toggle off) so Dashboard/Dispensing/Calibration aren't
        # stuck locked out waiting for a schedule that will never run again.
        # Without this, only manually toggling Timing off again could ever
        # free the lock, even though "Timer completed" implies nothing is
        # controlling the motor anymore.
        timing_stop_event.set()
        timing_state["active"] = False
        timing_state["toggle"] = False
        timing_state["status"] = "Timer completed."
        timing_state["running"] = False
        if motor_lock["owner"] == "timing":
            motor_lock["owner"] = None

    start_fired = [False]
    stop_fired = [False]

    def watch():
            while not timing_stop_event.is_set():
                # status_socket sets connection_lost the instant it notices
                # the pump has gone unreachable WHILE timing_state["running"]
                # is True (i.e. the motor is actually spinning right now
                # because of this schedule) - stand down immediately instead
                # of trusting a stop() that may never land, same reasoning
                # as Dispensing. A schedule that hasn't started yet is
                # deliberately NOT affected (status_socket only sets this
                # flag while "running" is True), so a brief disconnect blip
                # before the scheduled time won't cancel a run that's still
                # due to happen - it should still fire on time if the pump
                # is back by then.
                if timing_state["running"] and timing_state["connection_lost"]:
                    timing_stop_event.set()
                    timing_state["active"] = False
                    timing_state["toggle"] = False
                    timing_state["status"] = "Lost connection to pump - stopped."
                    timing_state["running"] = False
                    if motor_lock["owner"] == "timing":
                        motor_lock["owner"] = None
                    break

                if req.start_enabled and in_window(req.start_h, req.start_m, req.start_s):
                    if not start_fired[0]:
                        start_fired[0] = True
                        pump.set_speed(safe_rpm)
                        pump.set_direction(req.forward)
                        pump.start()
                        timing_state["running"] = True
                        if req.start_freq == "once" and not req.stop_enabled:
                            finish()
                            break

                if req.stop_enabled and in_window(req.stop_h, req.stop_m, req.stop_s):
                    if not stop_fired[0]:
                        stop_fired[0] = True
                        pump.stop()
                        timing_state["running"] = False
                        if req.stop_freq == "once":
                            finish()
                            break

                time.sleep(0.25)

    timing_watch_thread = threading.Thread(target=watch, daemon=True)
    timing_watch_thread.start()
    return {"ok": True}


@app.post("/api/timing/cancel")
def timing_cancel():
    _cancel_timing()
    pump.stop()
    return {"ok": True}


# --- Common Mode (recipes) ---------------------------------------------------
# Saved presets only - applying one just fills in the Dispensing fields
# client-side, it doesn't run the motor from here.
@app.get("/api/recipes")
def get_recipes():
    return {"recipes": settings.get("recipes", [])}


@app.post("/api/recipes")
def add_recipe(req: RecipeRequest):
    recipes = settings.setdefault("recipes", [])
    recipes.append(req.model_dump())
    save_settings()
    return {"ok": True, "recipes": recipes}


@app.delete("/api/recipes/{idx}")
def delete_recipe(idx: int):
    recipes = settings.get("recipes", [])
    if 0 <= idx < len(recipes):
        recipes.pop(idx)
        save_settings()
    return {"ok": True, "recipes": recipes}


@app.post("/api/recipes/clear")
def clear_recipes():
    settings["recipes"] = []
    save_settings()
    return {"ok": True, "recipes": []}


# --- Calibration --------------------------------------------------------
# Same idea as the old project: run a known volume at a known RPM, measure
# what actually came out, and Apply computes a correction factor that
# Dispensing then uses to stretch/shrink its run time for accurate delivery.
@app.get("/api/calibration")
def get_calibration():
    return {"factor": settings.get("calib1", 1.0), **calib_state}


@app.post("/api/calibration/run")
def calibration_run(req: CalibrateRunRequest):
    if motor_lock["owner"] not in (None, "calibration"):
        return {"ok": False, "error": lock_error(motor_lock["owner"])}
    if calib_state["running"]:
        return {"ok": False, "error": "A calibration run is already in progress."}
    if req.vol <= 0:
        return {"ok": False, "error": "Target volume must be greater than 0."}
    status = pump.read_status()
    if not status.get("connected"):
        return {"ok": False, "error": "Pump is not connected. Check the cable and try again."}

    tube = state["tube"]
    rpm = max(1, min(MAX_RPM, req.rpm))
    run_t = calc_run_time(tube, rpm, req.vol)
    if run_t <= 0:
        return {"ok": False, "error": "Cannot calculate run time - check RPM and tube settings."}
    flow = calc_flow_rate(tube, rpm)

    settings["last_cal_vol"] = req.vol
    settings["last_cal_forward"] = req.forward
    save_settings()

    motor_lock["owner"] = "calibration"
    calib_state["running"] = True
    calib_state["connection_lost"] = False
    calib_state["status"] = f"Running {req.vol:.2f} mL @ {rpm:.1f} RPM..."

    def run():
        try:
            pump.set_speed(rpm)
            pump.set_direction(req.forward)
            start_t = time.time()
            target_stop_time = start_t + run_t
            started_ok = pump.start()
            if started_ok:
                while time.time() < target_stop_time:
                    # Same live check as Dispensing/Timing - set by
                    # status_socket the instant contact is lost while this
                    # run is in progress, checked here for free every 50ms.
                    if calib_state["connection_lost"]:
                        break
                    time.sleep(0.05)
            pump.stop_fast_then_verify()
            calib_state["status"] = (
                "Lost connection to pump - stopped." if calib_state["connection_lost"]
                else "Done! Measure the actual liquid, enter it below, then Apply."
            )
        finally:
            calib_state["running"] = False
            if motor_lock["owner"] == "calibration":
                motor_lock["owner"] = None

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "time": round(run_t, 2), "flow": round(flow, 3)}

@app.post("/api/calibration/apply")
def calibration_apply(req: CalibrateApplyRequest):
    if req.target <= 0:
        return {"ok": False, "error": "Target volume must be greater than 0."}
    if req.actual <= 0:
        return {"ok": False, "error": "Actual volume must be greater than 0."}
    factor = round(req.target / req.actual, 4)
    settings["calib1"] = factor
    settings["last_cal_vol"] = req.target
    settings["last_cal_actual"] = req.actual
    save_settings()
    calib_state["status"] = f"Factor: {factor:.4f} | Target: {req.target:.2f} mL | Actual: {req.actual:.2f} mL"
    return {"ok": True, "factor": factor}


@app.post("/api/calibration/reset")
def calibration_reset():
    settings["calib1"] = 1.0
    save_settings()
    calib_state["status"] = "Reset. Factor = 1.0 (no correction)"
    return {"ok": True, "factor": 1.0}


# --- WebSocket: live status pushed to the frontend every 150ms ------------
@app.websocket("/ws/status")
async def status_socket(ws: WebSocket):
    await ws.accept()
    last_tick = time.time()
    # If the wire/adapter is disconnected, every read fails - polling at the
    # normal 150ms rate just hammers a dead port pointlessly (and, combined
    # with modbus_pump.py's own internal retries, adds up to real CPU/serial
    # churn for no benefit). Back off the poll interval the longer it stays
    # disconnected, and snap straight back to 150ms the moment it reconnects.
    consecutive_failures = 0
    was_disconnected = False
    try:
        while True:
            # read_status() is a blocking serial call - on real hardware a slow
            # or failing read can take up to the client's 1s timeout. Running it
            # inline here would freeze the whole asyncio event loop (and every
            # other request, like the RPM slider) for that long, so it's pushed
            # to a worker thread instead.
            #
            # Wrapped defensively - an unexpected exception here (as opposed
            # to a normal "no reply" which read_status() already turns into
            # {"connected": False}) must NOT be allowed to escape and kill
            # this whole websocket loop. If it did, the frontend's
            # ws.onclose handler would show the disconnect alarm even
            # though the pump itself might be completely fine - a false
            # alarm caused by a software bug, not a real unplugged cable.
            try:
                status = await asyncio.to_thread(pump.read_status)
            except Exception:
                status = {"connected": False}
            now = time.time()
            dt = now - last_tick
            last_tick = now

            state["connected"] = bool(status.get("connected"))

            if status.get("connected"):
                consecutive_failures = 0
                if was_disconnected:
                    # We have no idea what the motor did while we had no way
                    # to reach it (kept spinning, ignored a mid-run stop,
                    # etc.) - the only safe assumption on regaining contact
                    # is to force it stopped, not to trust whatever state it
                    # claims or silently resume as if nothing happened.
                    was_disconnected = False
                    asyncio.create_task(asyncio.to_thread(pump.stop))
                    # Clear any "Lost connection" message left over from the
                    # outage - without this, the Dispensing/Timing/
                    # Calibration status text kept claiming the pump was
                    # still unreachable indefinitely after it had actually
                    # come back, since nothing ever overwrote it again until
                    # the next time that page was used.
                    if dispense_state["status"] == "Lost connection to pump - stopped.":
                        dispense_state["status"] = "Ready"
                    if timing_state["status"] == "Lost connection to pump - stopped.":
                        timing_state["status"] = "Timer not active"
                    if calib_state["status"] == "Lost connection to pump - stopped.":
                        calib_state["status"] = "Run calibration to start"
            else:
                consecutive_failures += 1
                if not was_disconnected:
                    # The exact moment contact is FIRST lost (not every
                    # subsequent still-disconnected tick after it) - a cable
                    # pulled mid-run otherwise leaves the motor spinning
                    # with whatever it was last told, and nothing would
                    # notice until a timed loop finished and lied about
                    # "Complete". Two things happen right here:
                    #  1. A best-effort stop attempt - the one moment it has
                    #     any real chance of landing (e.g. a flaky
                    #     connection blipping rather than a fully unplugged
                    #     cable), same reasoning as the reconnect-time
                    #     forced stop above.
                    #  2. Any loop that's actually driving the motor right
                    #     now gets told to stand down immediately, instead
                    #     of each polling read_status() itself (which would
                    #     just add more traffic to an already-failing port).
                    #     Deliberately does NOT touch a Timing schedule that
                    #     is merely waiting for a future Start time - see
                    #     the "running" check in watch() - a brief blip
                    #     shouldn't cancel a run that hasn't happened yet.
                    asyncio.create_task(asyncio.to_thread(pump.stop))
                    if dispense_state["running"]:
                        dispense_state["connection_lost"] = True
                    if timing_state["running"]:
                        timing_state["connection_lost"] = True
                    if calib_state["running"]:
                        calib_state["connection_lost"] = True
                was_disconnected = True

            if status.get("running"):
                # Forward and Reverse are BOTH filling operations here, just
                # routed to two different outlets/vessels ("this side or
                # that side") - not a fill/drain pair. So both directions
                # accumulate the same way, using the REAL elapsed time since
                # the last tick, not a hardcoded 150ms - read_status() itself
                # can take anywhere from ~10ms to 300ms+ on real hardware
                # (settle delay + retries), so assuming a fixed 150ms
                # silently under-counts volume relative to the live Flow
                # rate readout, which is always computed fresh from the real
                # RPM.
                #
                # NOTE: this must trigger for BOTH directions, not just
                # forward - it used to be gated on "status.get('forward')"
                # at the top of this if, which meant reverse never moved
                # volume_ml at all (the Dashboard's Volume readout and
                # vessel animation stayed frozen while running in reverse).
                # An earlier version of this also SUBTRACTED on reverse,
                # treating it as suck-back/draining - wrong for this setup,
                # where reverse is a full second fill direction.
                flow = calc_flow_rate(state["tube"], status["rpm"])
                state["volume_ml"] += flow * (dt / 60)
            status["volume_ml"] = round(state["volume_ml"], 3)
            status["lock"] = motor_lock["owner"]
            status["dispensing"] = dict(dispense_state)
            status["timing"] = dict(timing_state)
            status["calibration"] = {"factor": settings.get("calib1", 1.0), **calib_state}
            await ws.send_json(status)
            # Ramp from 150ms up to a max of 2s the longer it stays
            # disconnected, so the UI still updates responsively for the
            # first second or so of a genuine reconnect attempt.
            poll_interval = min(2.0, 0.15 * (1.5 ** min(consecutive_failures, 10)))
            await asyncio.sleep(poll_interval)
    except WebSocketDisconnect:
        pass


# --- Serve frontend --------------------------------------------------------
# Mounted LAST and at "/" so it only catches requests that didn't match
# an API route above. html=True makes it auto-serve index.html at "/",
# and resolves "css/style.css" / "js/app.js" correctly since they're
# relative to the same root the page was served from.
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
