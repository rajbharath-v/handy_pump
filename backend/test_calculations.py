"""
test_calculations.py

Unit tests for calculations.py - the pure flow/volume/time/RPM math used
throughout the app (Dispensing's Required RPM, Calibration's run time,
Suck-Back's reversal duration, etc). No hardware, no FastAPI, no threads -
these are plain deterministic functions, so every expected value below was
worked out by hand first (see the comments) and can be trusted independent
of whether the app itself is running.

Run with (from the backend/ directory):
    pip install pytest --break-system-packages
    pytest test_calculations.py -v
"""
import pytest

from calculations import (
    calc_flow_rate, calc_run_time, calc_volume, calc_required_rpm,
    calc_suckback_time, calc_calibration_factor, TUBE_MAX_FLOW, MAX_RPM,
)


# ---------- calc_flow_rate: (TUBE_MAX_FLOW[tube] / MAX_RPM) * rpm ----------

def test_flow_rate_at_max_rpm_equals_tube_max():
    # By definition, TUBE_MAX_FLOW is the flow AT 400 RPM - running at
    # exactly MAX_RPM should return exactly that table value for every tube.
    for tube, max_flow in TUBE_MAX_FLOW.items():
        assert calc_flow_rate(tube, MAX_RPM) == pytest.approx(max_flow)


def test_flow_rate_is_linear_in_rpm():
    # 220 mL/min max for 16# -> half RPM must give exactly half flow.
    assert calc_flow_rate("16#", 200) == pytest.approx(110.0)
    assert calc_flow_rate("16#", 100) == pytest.approx(55.0)


def test_flow_rate_at_zero_rpm_is_zero():
    for tube in TUBE_MAX_FLOW:
        assert calc_flow_rate(tube, 0) == 0.0


def test_flow_rate_unknown_tube_raises_keyerror():
    # Documents CURRENT behavior: calc_flow_rate does not validate its tube
    # argument. Endpoints that accept a caller-supplied tube string must
    # guard this themselves (see app.py's /api/calc/flow_rate, which now
    # does) rather than relying on this function to reject bad input.
    with pytest.raises(KeyError):
        calc_flow_rate("99#", 100)


# ---------- calc_run_time: (volume_ml / flow) * 60, guarded at flow<=0 ----

def test_run_time_one_full_minute_at_max_flow():
    # At 400 RPM, 16# delivers 220 mL/min - asking for exactly 220 mL
    # should take exactly 60 seconds (one minute).
    assert calc_run_time("16#", 400, 220) == pytest.approx(60.0)


def test_run_time_scales_with_volume():
    # Half the volume at the same rate -> half the time.
    assert calc_run_time("16#", 400, 110) == pytest.approx(30.0)


def test_run_time_zero_rpm_returns_zero_not_a_crash():
    # flow == 0 here - must hit the guard and return 0.0, not divide by zero.
    assert calc_run_time("16#", 0, 10) == 0.0


# ---------- calc_volume: flow * (seconds / 60) - inverse of run_time -----

def test_volume_is_inverse_of_run_time():
    tube, rpm, vol = "25#", 300, 50.0
    seconds = calc_run_time(tube, rpm, vol)
    assert calc_volume(tube, rpm, seconds) == pytest.approx(vol)


def test_volume_at_max_rpm_one_minute():
    for tube, max_flow in TUBE_MAX_FLOW.items():
        assert calc_volume(tube, MAX_RPM, 60) == pytest.approx(max_flow)


# ---------- calc_required_rpm: exact algebraic inverse of calc_flow_rate -

def test_required_rpm_is_max_rpm_for_max_flow_target():
    # Wanting the tube's own max-flow volume within exactly 60s should
    # require exactly MAX_RPM.
    for tube, max_flow in TUBE_MAX_FLOW.items():
        rpm = calc_required_rpm(tube, max_flow, 60)
        assert rpm == pytest.approx(MAX_RPM)


def test_required_rpm_round_trips_through_flow_rate():
    # This is the actual chain dispensing_start() runs in app.py: given a
    # target volume/time, the RPM it computes must, when fed back through
    # calc_flow_rate, reproduce the SAME volume over the SAME time - i.e.
    # required_rpm and flow_rate must be true inverses of each other.
    tube, vol, seconds = "16#", 10.0, 30.0
    rpm = calc_required_rpm(tube, vol, seconds)
    flow = calc_flow_rate(tube, rpm)
    recovered_vol = flow * (seconds / 60)
    assert recovered_vol == pytest.approx(vol)
    # Concrete worked value: flow_needed = (10/30)*60 = 20 mL/min;
    # rpm = (20/220)*400 = 36.3636... RPM.
    assert rpm == pytest.approx(36.3636, abs=0.001)


def test_required_rpm_matches_manual_calibration_example():
    # Dispensing's own worked example: 10 mL in 70s on 16# tube (the
    # exact numbers saved in this project's default recipes).
    rpm = calc_required_rpm("16#", 10.0, 70.0)
    # flow_needed = (10/70)*60 = 8.5714 mL/min; rpm = (8.5714/220)*400
    assert rpm == pytest.approx(15.584, abs=0.01)
    assert rpm < MAX_RPM  # achievable


# ---------- calc_suckback_time: (angle/360) * (60/rpm) --------------------

def test_suckback_full_revolution_at_60rpm_is_one_second():
    # 60 RPM = 1 revolution per second by definition - a full 360 degree
    # reversal at that speed must take exactly 1.0s.
    assert calc_suckback_time(360, 60) == pytest.approx(1.0)


def test_suckback_half_revolution_is_half_the_time():
    assert calc_suckback_time(180, 30) == pytest.approx(1.0)
    assert calc_suckback_time(90, 30) == pytest.approx(0.5)


def test_suckback_zero_angle_is_zero_time():
    assert calc_suckback_time(0, 100) == 0.0


def test_suckback_zero_or_negative_rpm_returns_zero_not_a_crash():
    assert calc_suckback_time(45, 0) == 0.0
    assert calc_suckback_time(45, -10) == 0.0


# ---------- calc_calibration_factor: target/actual, guarded at actual<=0 -

def test_calibration_factor_perfect_delivery_is_one():
    assert calc_calibration_factor(10, 10) == pytest.approx(1.0)


def test_calibration_factor_under_delivery_is_above_one():
    # Pump only delivered 8mL when 10mL was expected - it under-delivers,
    # so the factor must be > 1 (per the function's own docstring) to make
    # future runs last longer.
    factor = calc_calibration_factor(10, 8)
    assert factor > 1.0
    assert factor == pytest.approx(1.25)


def test_calibration_factor_over_delivery_is_below_one():
    factor = calc_calibration_factor(10, 12)
    assert factor < 1.0
    assert factor == pytest.approx(0.8333, abs=0.001)


def test_calibration_factor_zero_actual_returns_default_not_a_crash():
    # actual_ml <= 0 must hit the guard (division by zero otherwise).
    assert calc_calibration_factor(10, 0) == 1.0
    assert calc_calibration_factor(10, -5) == 1.0


# ---------- Table sanity ---------------------------------------------------

def test_tube_table_matches_frontend_options():
    # Every tube offered in the Common Mode recipe dropdown (index.html)
    # and Configuration's tube selector must exist here, or picking that
    # tube anywhere in the UI would 500 on the first calc call.
    expected_tubes = {"13#", "14#", "19#", "16#", "25#"}
    assert set(TUBE_MAX_FLOW.keys()) == expected_tubes
    assert all(v > 0 for v in TUBE_MAX_FLOW.values())


def test_max_rpm_below_hardware_ceiling():
    # modbus_pump.py's REG_SPEED comment documents the pump's own hardware
    # range as 0.1-600 rpm - MAX_RPM is a deliberately LOWER software safety
    # cap, so it must never exceed the hardware's real ceiling.
    assert MAX_RPM <= 600
