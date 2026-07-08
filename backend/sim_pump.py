"""
sim_pump.py

A fake pump that behaves like the real Pump class (same method names),
so the rest of the app can't tell the difference. This lets you test
the whole UI - animations, calculations, start/stop - before your
IFD6500 and physical pump are wired up and connected.

Switch between this and the real modbus_pump.Pump via settings.json
("simulate": true/false).
"""

import time


class SimPump:
    def __init__(self, slave_id: int):
        self.slave_id = slave_id
        self.is_running = False
        self.forward = True
        self.rpm = 0.0

    def start(self) -> bool:
        self.is_running = True
        return True

    def stop(self) -> bool:
        self.is_running = False
        return True

    def set_direction(self, forward: bool) -> bool:
        self.forward = forward
        return True

    def set_speed(self, rpm: float) -> bool:
        self.rpm = rpm
        return True

    def read_status(self) -> dict:
        return {
            "connected": True,
            "running": self.is_running,
            "forward": self.forward,
            "rpm": round(self.rpm, 2),
        }
