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
import json
import logging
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
    # sys.executable is the real .exe's location on disk - stable across
    # restarts, and where the client would expect their config to live.
    BASE_DIR = Path(sys.executable).parent
    FRONTEND_DIR = Path(sys._MEIPASS) / "frontend"
else:
    BASE_DIR = Path(__file__).parent
    FRONTEND_DIR = Path(__file__).parent.parent / "frontend"

SETTINGS_PATH = BASE_DIR / "settings.json"
app = FastAPI(title="Pump HMI Pro")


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
}


def load_settings() -> dict:
    # First run on a new machine (or a fresh install) won't have a
    # settings.json next to the .exe yet - create one with sane defaults
    # instead of crashing, so the app can still open and the person can
    # configure their COM port from the Settings page.
    if not SETTINGS_PATH.exists():
        with open(SETTINGS_PATH, "w") as f:
            json.dump(DEFAULT_SETTINGS, f, indent=2)
        return dict(DEFAULT_SETTINGS)
    with open(SETTINGS_PATH) as f:
        return json.load(f)


settings = load_settings()


def save_settings():
    with open(SETTINGS_PATH, "w") as f:
        json.dump(settings, f, indent=2)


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
    if settings.get("simulate", True):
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
    connect_result = client.connect()
    print(f"[DEBUG] client.connect() returned: {connect_result}")
    print(f"[DEBUG] port={settings.get('port')!r} baudrate={settings.get('baudrate')} parity={settings.get('parity')!r}")
    try:
        import serial.tools.list_ports
        ports = [p.device for p in serial.tools.list_ports.comports()]
        print(f"[DEBUG] pyserial sees these ports: {ports}")
    except Exception as e:
        print(f"[DEBUG] pyserial port listing FAILED: {e!r}")
    new_pump = Pump(client, settings.get("slave1", 1))
    # Dashboard's manual RPM slider needs "Transferring" mode - the pump can
    # come up in "Dispensing" mode (e.g. left over from a previous session
    # or its factory default), which silently rejects direct speed writes.
    new_pump.set_working_mode(WORKING_MODE_TRANSFERRING)
    return new_pump


pump = build_pump()

# Tracks accumulated dispensed volume for the dashboard readout.
# In a real dispense cycle this gets reset to 0 at the start of each run.
state = {"volume_ml": 0.0, "tube": settings.get("tube1", "16#")}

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
}
dispense_stop_event = threading.Event()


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
}
timing_stop_event = threading.Event()
timing_watch_thread = None  # the currently-active watch() thread, if any


def _cancel_timing():
    timing_stop_event.set()
    if timing_watch_thread is not None:
        timing_watch_thread.join(timeout=1.0)
    timing_state["active"] = False
    timing_state["status"] = "Timer cancelled."


# --- Calibration state -------------------------------------------------------
# Unlike Dispensing/Timing there's no persistent ON/OFF toggle here (matches
# the old project) - Start Calibration Run just transiently claims the motor
# lock for the duration of that one run, then releases it automatically.
calib_state = {
    "running": False,
    "status": "Run calibration to start",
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
    return {"flow_rate_ml_min": round(calc_flow_rate(tube, rpm), 4)}


@app.get("/api/calc/required_rpm")
def get_required_rpm(tube: str, volume_ml: float, seconds: float):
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
    dispense_stop_event.clear()
    dispense_state.update({
        "running": True, "cycle": 0, "total_cycles": req.repeat,
        "status": "Starting...", "pct": 0.0,
    })

    connection_lost = [False]  # list so the closure below can mutate it

    def run():
        try:
            pump.stop()
            time.sleep(0.05)
            for cycle in range(req.repeat):
                if dispense_stop_event.is_set() or connection_lost[0]:
                    break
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
                last_conn_check = start_t
                while started_ok:
                    if dispense_stop_event.is_set():
                        break
                    elapsed = time.time() - start_t
                    if time.time() >= target_stop_time:
                        break
                    # Periodically confirm we still have contact with the
                    # pump. If the wire/adapter gets disconnected mid-run,
                    # blindly finishing the timed window and reporting
                    # "Complete" would be a lie - we'd have no way to know
                    # if the motor is even still spinning, in which
                    # direction, or whether stop() below will ever reach it.
                    dispense_state["pct"] = min(100, (elapsed / run_t) * 100) if run_t > 0 else 100
                    time.sleep(0.05)
                pump.stop_fast_then_verify()  # the ONE stop call, right here after the loop
                print(f"[TIMING] stop() call took={pump.last_stop_latency:.3f}s")
                # Suck-back angle is a global setting (like calibration factor),
                # configured once in Settings -> Suck-Back, not re-entered per
                # dispense - matches the old project and the real controller.
                suckback_angle = settings.get("suckback1", 0.0)
                is_last_cycle = (cycle == req.repeat - 1)
                if suckback_angle > 0 and rpm > 0 and started_ok and not connection_lost[0] and is_last_cycle:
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
                if not dispense_stop_event.is_set() and not connection_lost[0]:
                    dispense_state["pct"] = 100

                if cycle < req.repeat - 1 and not dispense_stop_event.is_set() and not connection_lost[0]:
                    dispense_state["status"] = f"Pausing {req.pause:.1f}s..."
                    time.sleep(req.pause)
        finally:
            dispense_state["running"] = False
            dispense_state["status"] = (
                "Lost connection to pump - stopped." if connection_lost[0]
                else "Stopped by user." if dispense_stop_event.is_set()
                else f"Complete - {req.repeat} cycle(s) done."
            )

    threading.Thread(target=run, daemon=True).start()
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
        if motor_lock["owner"] == "timing":
            motor_lock["owner"] = None
            
    start_fired = [False]
    stop_fired = [False]

    def watch():
            while not timing_stop_event.is_set():
                if req.start_enabled and in_window(req.start_h, req.start_m, req.start_s):
                    if not start_fired[0]:
                        start_fired[0] = True
                        pump.set_speed(req.rpm)
                        pump.set_direction(req.forward)
                        pump.start()
                        if req.start_freq == "once" and not req.stop_enabled:
                            finish()
                            break

                if req.stop_enabled and in_window(req.stop_h, req.stop_m, req.stop_s):
                    if not stop_fired[0]:
                        stop_fired[0] = True
                        pump.stop()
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

    motor_lock["owner"] = "calibration"
    calib_state["running"] = True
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
                    time.sleep(0.05)
            pump.stop_fast_then_verify()
            calib_state["status"] = "Done! Measure the actual liquid, enter it below, then Apply."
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
            status = await asyncio.to_thread(pump.read_status)
            now = time.time()
            dt = now - last_tick
            last_tick = now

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
            else:
                consecutive_failures += 1
                was_disconnected = True

            if status.get("running") and status.get("forward"):
                # Only accumulate on FORWARD motion. Reverse (suck-back)
                # retracts a small amount of already-dispensed liquid back
                # into the tube to prevent dripping - it isn't dispensing
                # more, so it shouldn't add to this total. Without this
                # check, every suck-back reversal was counted as MORE
                # volume dispensed, when physically the opposite is true.
                #
                # Accumulate using the REAL elapsed time since the last
                # tick, not a hardcoded 150ms - read_status() itself can take
                # anywhere from ~10ms to 300ms+ on real hardware (settle delay
                # + retries), so assuming a fixed 150ms silently under-counts
                # volume relative to the live Flow rate readout, which is
                # always computed fresh from the real RPM.
                flow = calc_flow_rate(state["tube"], status["rpm"])
                if status.get("forward"):
                    state["volume_ml"] += flow * (dt / 60)
                else:
                    # Reverse motion pulls liquid back out of the vessel -
                    # the level should visibly drain, not just freeze in
                    # place, so the animation matches what's physically
                    # happening. Floored at 0 so it can't go negative.
                    state["volume_ml"] = max(0.0, state["volume_ml"] - flow * (dt / 60))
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
