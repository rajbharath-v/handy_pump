"""
calculations.py

All the flow/volume/time math for the OEM-KTB010 pump.
Same formula shapes as the old Shenchen project - only the numbers changed
(400 RPM max instead of 350, and 5 tube sizes instead of 4).
"""

MAX_RPM = 400

# Max flow rate (mL/min) at 400 RPM for each tube size.
# 14# corrected from the original datasheet figure (62.40) to 44.67, measured
# directly against real hardware: 24 real dispense tests spanning 10-400 RPM
# fit a straight line through the origin at R^2=0.99888 (confirms the RPM/
# flow relationship IS linear - the datasheet number was just wrong for this
# actual tube/pump, not a non-linearity problem). The other 4 tubes are still
# the original unverified datasheet figures - don't assume they have the
# same ~28% error without testing each one the same way.
TUBE_MAX_FLOW = {
    "13#": 19.50,
    "14#": 44.67,
    "19#": 125.00,
    "16#": 220.00,
    "25#": 406.00,
}


def calc_flow_rate(tube: str, rpm: float) -> float:
    """mL/min delivered at a given RPM for a given tube size."""
    return (TUBE_MAX_FLOW[tube] / MAX_RPM) * rpm


def calc_run_time(tube: str, rpm: float, volume_ml: float) -> float:
    """Seconds needed to deliver a target volume at a given RPM."""
    flow = calc_flow_rate(tube, rpm)
    if flow <= 0:
        return 0.0
    return (volume_ml / flow) * 60


def calc_volume(tube: str, rpm: float, seconds: float) -> float:
    """mL delivered after running for a given number of seconds."""
    flow = calc_flow_rate(tube, rpm)
    return flow * (seconds / 60)


def calc_required_rpm(tube: str, volume_ml: float, dispense_seconds: float) -> float:
    """RPM needed to deliver a target volume within a target time."""
    flow_needed = (volume_ml / dispense_seconds) * 60
    return (flow_needed / TUBE_MAX_FLOW[tube]) * MAX_RPM


def calc_suckback_time(angle_deg: float, rpm: float) -> float:
    """Seconds to run the suck-back reversal for a given angle and speed."""
    if rpm <= 0:
        return 0.0
    return (angle_deg / 360) * (60 / rpm)


def calc_calibration_factor(target_ml: float, actual_ml: float) -> float:
    """>1 means the pump under-delivers and needs to run longer next time."""
    if actual_ml <= 0:
        return 1.0
    return target_ml / actual_ml
