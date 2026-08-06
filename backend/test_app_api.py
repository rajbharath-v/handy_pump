"""
test_app_api.py

FastAPI TestClient tests for app.py's REST endpoints - validation logic,
the motor lock state machine, and clamping/error paths. Runs entirely
against SimPump, never real hardware.

SAFETY: importing app.py runs its module-level `pump = build_pump()`
against your REAL settings.json (including your real COM port). That's
harmless on a machine without the port present (build_pump()/connect()
degrade to "not connected" rather than crashing), but to actually exercise
the working (connected) code paths, this file force-switches to simulate
mode IN MEMORY ONLY right after import, and monkeypatches save_settings()
to a no-op for the whole session. Your real settings.json (COM port,
calibration factor, saved recipes) is never read from again after startup
and never written to by anything in here.

Run with (from the backend/ directory - NOT a bare `pytest`, which would
also try to collect test_connection.py, a standalone hardware script, not
a pytest suite):
    pip install pytest httpx --break-system-packages
    pytest test_app_api.py -v
"""
import pytest
from fastapi.testclient import TestClient

import app as app_module

# --- Force simulate mode + neutralize disk writes, in memory only ---------
app_module.settings["simulate"] = True
app_module.pump = app_module.build_pump()
app_module.save_settings = lambda: None  # never touch the real settings.json

client = TestClient(app_module.app)


@pytest.fixture(autouse=True)
def reset_state():
    """Every test starts from a clean, idle, unlocked pump."""
    # Belt-and-suspenders: tell any thread left over from a previous test
    # (there shouldn't be one - see the explicit cleanup below - but a
    # stray background thread silently corrupting a LATER test's assertions
    # would be a nasty, hard-to-spot failure mode) to stand down.
    app_module.dispense_stop_event.set()
    app_module.timing_stop_event.set()
    # Actually wait for a leftover thread to exit, not just signal it - a
    # dispensing run's background thread can still be mid suck-back (a real,
    # if short, time.sleep()) even after the stop event is set, since that
    # sleep isn't itself interruptible by the event. Without joining, that
    # thread's trailing pump.set_speed()/set_direction() calls could land
    # WHILE the next test is already mid-assertion against the same
    # SimPump instance (which has no locking of its own, unlike the real
    # Pump class) - a rare but real source of cross-test flakiness.
    if app_module.dispensing_thread is not None and app_module.dispensing_thread.is_alive():
        app_module.dispensing_thread.join(timeout=2.0)
    if app_module.timing_watch_thread is not None and app_module.timing_watch_thread.is_alive():
        app_module.timing_watch_thread.join(timeout=2.0)

    app_module.pump.stop()
    app_module.pump.set_speed(0)
    app_module.motor_lock["owner"] = None
    app_module.state["volume_ml"] = 0.0
    app_module.dispense_state.update({
        "toggle": False, "running": False, "cycle": 0, "total_cycles": 0,
        "status": "Ready", "pct": 0.0, "connection_lost": False,
    })
    app_module.timing_state.update({
        "toggle": False, "active": False, "status": "Timer not active",
        "running": False, "connection_lost": False,
    })
    app_module.calib_state.update({
        "running": False, "status": "Run calibration to start",
        "connection_lost": False,
    })
    yield


# ---------- Dashboard: start/stop/speed/direction --------------------------

def test_start_stop_roundtrip():
    r = client.post("/api/pump/start")
    assert r.status_code == 200
    assert r.json()["ok"] is True

    r = client.post("/api/pump/stop")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_speed_is_clamped_to_max_rpm():
    r = client.post("/api/pump/speed", json={"rpm": 99999})
    assert r.json()["ok"] is True
    assert r.json()["rpm"] == 400  # MAX_RPM


def test_speed_is_clamped_to_zero_minimum():
    r = client.post("/api/pump/speed", json={"rpm": -50})
    assert r.json()["rpm"] == 0


def test_direction_toggle_reflected_in_check():
    r = client.post("/api/pump/direction", json={"forward": False})
    assert r.json()["ok"] is True
    status = client.get("/api/pump/check").json()
    assert status["forward"] is False

    r = client.post("/api/pump/direction", json={"forward": True})
    assert r.json()["ok"] is True
    status = client.get("/api/pump/check").json()
    assert status["forward"] is True


def test_volume_reset():
    app_module.state["volume_ml"] = 42.0
    r = client.post("/api/pump/reset_volume")
    assert r.json()["ok"] is True
    assert app_module.state["volume_ml"] == 0.0


# ---------- Motor lock state machine ----------------------------------------

def test_dashboard_blocked_while_dispensing_owns_lock():
    client.post("/api/dispensing/toggle", json={"on": True})
    r = client.post("/api/pump/start")
    assert r.json()["ok"] is False
    assert "Dispensing" in r.json()["error"]


def test_timing_blocked_while_dispensing_owns_lock():
    client.post("/api/dispensing/toggle", json={"on": True})
    r = client.post("/api/timing/toggle", json={"on": True})
    assert r.json()["ok"] is False
    assert "Dispensing" in r.json()["error"]


def test_dispensing_blocked_while_timing_owns_lock():
    client.post("/api/timing/toggle", json={"on": True})
    r = client.post("/api/dispensing/toggle", json={"on": True})
    assert r.json()["ok"] is False
    assert "Timing" in r.json()["error"]


def test_lock_released_after_toggle_off():
    client.post("/api/dispensing/toggle", json={"on": True})
    client.post("/api/dispensing/toggle", json={"on": False})
    r = client.post("/api/pump/start")
    assert r.json()["ok"] is True


def test_same_owner_can_retoggle_on_without_conflict():
    # Toggling Dispensing ON while it already owns the lock must not be
    # treated as a conflict with itself.
    client.post("/api/dispensing/toggle", json={"on": True})
    r = client.post("/api/dispensing/toggle", json={"on": True})
    assert r.json()["ok"] is True


# ---------- Dispensing validation -------------------------------------------

def test_dispensing_requires_toggle_on():
    r = client.post("/api/dispensing/start", json={"vol": 10, "time": 30})
    assert r.json()["ok"] is False
    assert "toggle" in r.json()["error"].lower()


def test_dispensing_rejects_zero_volume():
    client.post("/api/dispensing/toggle", json={"on": True})
    r = client.post("/api/dispensing/start", json={"vol": 0, "time": 30})
    assert r.json()["ok"] is False


def test_dispensing_rejects_zero_time():
    client.post("/api/dispensing/toggle", json={"on": True})
    r = client.post("/api/dispensing/start", json={"vol": 10, "time": 0})
    assert r.json()["ok"] is False


def test_dispensing_rejects_zero_repeat():
    client.post("/api/dispensing/toggle", json={"on": True})
    r = client.post("/api/dispensing/start", json={"vol": 10, "time": 30, "repeat": 0})
    assert r.json()["ok"] is False


def test_dispensing_rejects_physically_unachievable_target():
    # 16# tube maxes out at 220 mL/min (400 RPM) - 10,000 mL in 1 second
    # needs a flow rate nothing on this hardware can produce.
    client.post("/api/settings/tube", json={"tube": "16#"})
    client.post("/api/dispensing/toggle", json={"on": True})
    r = client.post("/api/dispensing/start", json={"vol": 10000, "time": 1})
    assert r.json()["ok"] is False
    assert "Not achievable" in r.json()["error"]


def test_dispensing_start_computes_correct_rpm_and_cleans_up():
    client.post("/api/settings/tube", json={"tube": "16#"})
    client.post("/api/dispensing/toggle", json={"on": True})
    # 10 mL in 30s at 16# -> flow_needed = 20 mL/min -> rpm = 20/220*400
    # = 36.36... -> rounded to 1 decimal = 36.4 (see calculations.py tests
    # for the full worked derivation).
    r = client.post("/api/dispensing/start", json={"vol": 10, "time": 30, "repeat": 1})
    assert r.json()["ok"] is True
    assert r.json()["rpm"] == pytest.approx(36.4, abs=0.05)
    # Stop it immediately rather than let the background thread run its
    # full (real) 30 seconds - the assertion above already covered what
    # this test cares about.
    client.post("/api/dispensing/stop")


# ---------- Timing validation ------------------------------------------------

def test_timing_requires_toggle_on():
    r = client.post("/api/timing/activate", json={
        "start_enabled": True, "start_h": 12, "start_m": 0, "start_s": 0,
        "stop_enabled": False,
    })
    assert r.json()["ok"] is False


def test_timing_rejects_stop_before_start():
    client.post("/api/timing/toggle", json={"on": True})
    r = client.post("/api/timing/activate", json={
        "start_enabled": True, "start_h": 12, "start_m": 0, "start_s": 0,
        "stop_enabled": True, "stop_h": 11, "stop_m": 0, "stop_s": 0,
    })
    assert r.json()["ok"] is False
    assert "Stop time must be after Start time" in r.json()["error"]


def test_timing_accepts_stop_after_start():
    client.post("/api/timing/toggle", json={"on": True})
    r = client.post("/api/timing/activate", json={
        "start_enabled": True, "start_h": 1, "start_m": 0, "start_s": 0,
        "stop_enabled": True, "stop_h": 2, "stop_m": 0, "stop_s": 0,
    })
    assert r.json()["ok"] is True
    client.post("/api/timing/cancel")


def test_timing_rejects_out_of_range_hour_at_the_schema_level():
    # Field(ge=0, le=23) must reject this BEFORE the endpoint body even
    # runs - this is the exact "277 hours" bug documented in TimingRequest.
    client.post("/api/timing/toggle", json={"on": True})
    r = client.post("/api/timing/activate", json={
        "start_enabled": True, "start_h": 277, "start_m": 0, "start_s": 0,
        "stop_enabled": False,
    })
    assert r.status_code == 422


def test_timing_requires_at_least_one_enabled():
    client.post("/api/timing/toggle", json={"on": True})
    r = client.post("/api/timing/activate", json={
        "start_enabled": False, "stop_enabled": False,
    })
    assert r.json()["ok"] is False


def test_timing_rejects_double_activate():
    client.post("/api/timing/toggle", json={"on": True})
    client.post("/api/timing/activate", json={
        "start_enabled": True, "start_h": 1, "start_m": 0, "start_s": 0,
        "stop_enabled": False,
    })
    r = client.post("/api/timing/activate", json={
        "start_enabled": True, "start_h": 2, "start_m": 0, "start_s": 0,
        "stop_enabled": False,
    })
    assert r.json()["ok"] is False
    assert "already active" in r.json()["error"].lower()
    client.post("/api/timing/cancel")


# ---------- Calibration -------------------------------------------------------

def test_calibration_apply_computes_factor():
    r = client.post("/api/calibration/apply", json={"target": 10, "actual": 8})
    assert r.json()["ok"] is True
    assert r.json()["factor"] == pytest.approx(1.25)


def test_calibration_apply_rejects_zero_actual():
    r = client.post("/api/calibration/apply", json={"target": 10, "actual": 0})
    assert r.json()["ok"] is False


def test_calibration_apply_rejects_zero_target():
    r = client.post("/api/calibration/apply", json={"target": 0, "actual": 10})
    assert r.json()["ok"] is False


def test_calibration_reset_restores_factor_of_one():
    client.post("/api/calibration/apply", json={"target": 10, "actual": 8})
    r = client.post("/api/calibration/reset")
    assert r.json()["factor"] == 1.0


# ---------- Suck-back --------------------------------------------------------

def test_suckback_angle_clamped_to_360():
    r = client.post("/api/settings/suckback", json={"angle": 500})
    assert r.json()["angle"] == 360.0


def test_suckback_angle_clamped_to_zero():
    r = client.post("/api/settings/suckback", json={"angle": -10})
    assert r.json()["angle"] == 0.0


def test_suckback_angle_within_range_unchanged():
    r = client.post("/api/settings/suckback", json={"angle": 180})
    assert r.json()["angle"] == 180.0


# ---------- Tube / calc endpoints --------------------------------------------

def test_unknown_tube_rejected_not_500():
    r = client.get("/api/calc/flow_rate", params={"tube": "99#", "rpm": 100})
    assert r.status_code == 200
    assert "error" in r.json()


def test_flow_rate_matches_calculations_module():
    r = client.get("/api/calc/flow_rate", params={"tube": "16#", "rpm": 400})
    assert r.json()["flow_rate_ml_min"] == pytest.approx(220.0)


def test_required_rpm_rejects_zero_seconds_not_500():
    r = client.get("/api/calc/required_rpm", params={"tube": "16#", "volume_ml": 10, "seconds": 0})
    assert r.status_code == 200
    assert "error" in r.json()


def test_set_unknown_tube_rejected():
    r = client.post("/api/settings/tube", json={"tube": "99#"})
    assert r.json()["ok"] is False


def test_set_known_tube_accepted():
    r = client.post("/api/settings/tube", json={"tube": "25#"})
    assert r.json()["ok"] is True
    assert r.json()["tube"] == "25#"
    # restore for any later test relying on the default
    client.post("/api/settings/tube", json={"tube": "16#"})


# ---------- Recipes CRUD (never touches the real settings.json - see the
# save_settings() monkeypatch at the top of this file) -----------------------

def test_recipe_add_and_delete_roundtrip():
    before = client.get("/api/recipes").json()["recipes"]
    r = client.post("/api/recipes", json={
        "tube": "16#", "vol": 5, "time": 20, "pause": 1, "repeat": 1,
        "speed": 60, "suckback": 0,
    })
    assert r.json()["ok"] is True
    after_add = client.get("/api/recipes").json()["recipes"]
    assert len(after_add) == len(before) + 1

    idx = len(after_add) - 1
    client.delete(f"/api/recipes/{idx}")
    after_delete = client.get("/api/recipes").json()["recipes"]
    assert len(after_delete) == len(before)
