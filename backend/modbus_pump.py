"""
modbus_pump.py

This is the ONLY file that talks directly to the physical pump.
Everything else in the app (API, frontend) calls methods on this class
and never touches Modbus registers directly. This keeps the "hardware
talking" logic in one place - if the pump protocol ever changes, you
only edit this file.

NOTE: the manufacturer's general "V Series MODBUS Communication Protocol"
doc documents 1000/1001 as Pump Head / Tubing Size selectors and 1008/1009
as Start/Stop/Direction - but that doc doesn't match this specific unit's
actual firmware. Live register scans against this hardware show registers
1004 and above (including 1008/1009) all reject with "Illegal Address" -
they simply aren't implemented here. Only 1000, 1001, and 1002 respond, and
1000/1001 have been physically confirmed as real Start/Stop/Direction on
this unit (watched the motor itself start/stop/reverse, not just the
software's own read-back). This unit apparently uses the simpler map the
old two-motor project was built for, not the full V Series register set.
"""

from pymodbus.client import ModbusSerialClient
import struct
import threading
import time

REG_START_STOP = 1000  # confirmed working by physically watching the motor start/stop
REG_DIRECTION = 1001   # confirmed working by physically watching the motor reverse
REG_SPEED = 1002       # float, 2 registers (1002-1003), 0.1-600 rpm
REG_WORKING_MODE = 1020  # 0 = Transferring, 1 = Dispensing

# In "Dispensing" mode the pump's own firmware rejects direct speed writes
# to REG_SPEED outright (Modbus exception "SlaveBusy") - it expects Volume
# (1015) + Time (1018) instead and controls its own speed internally. The
# dashboard's manual RPM slider needs "Transferring" mode, where REG_SPEED
# is the one in control - confirmed by direct testing, not from the doc
# (which doesn't say this write is rejected, only that the register is
# "invalid" in that mode).
WORKING_MODE_TRANSFERRING = 0
WORKING_MODE_DISPENSING = 1

# read_status() reads this whole span in ONE transaction (1000-1003) rather
# than separate reads per field - each Modbus transaction on this pump needs
# a turnaround gap (see SETTLE_TIME below), so fewer transactions = faster.
STATUS_READ_START = REG_START_STOP
STATUS_READ_COUNT = (REG_SPEED + 1) - REG_START_STOP + 1  # = 4

# This pump's RS485 transceiver needs a brief turnaround gap after answering
# one request before it reliably accepts the next - confirmed by direct
# testing: a write immediately after a read fails ~100% of the time, and
# succeeds reliably once request start times are spaced out. Every call
# below waits out this gap (if it hasn't already elapsed) before sending.
SETTLE_TIME = 0.1  # seconds

WRITE_ATTEMPTS = 3
WRITE_RETRY_DELAY = 0.05  # seconds between retries


class Pump:
    def __init__(self, client: ModbusSerialClient, slave_id: int):
        # client = the shared serial connection (one USB-RS485 cable, many pumps)
        # slave_id = which pump on that cable we're talking to (1 or 2)
        self.client = client
        self.slave_id = slave_id
        self.is_running = False
        # The status WebSocket polls read_status() every 150ms on one thread
        # while REST calls (start/stop/speed/direction) can land on another
        # thread at the same time. A serial port can't be read/written from
        # two threads at once, so every call below is serialized through
        # this lock - without it you get random "Access is denied" /
        # "Failed to connect" errors under concurrent use.
        self._lock = threading.Lock()
        self._last_txn_time = 0.0
        # How long the write+verify round-trip actually took the last time
        # stop() was called on THIS connection. The motor keeps physically
        # running for this whole round-trip (it hasn't received/confirmed
        # the stop yet) - callers that need a precise run duration (like
        # Dispensing) should send the stop command this many seconds EARLY,
        # so it finishes right at the target instead of starting there.
        # Starts at a conservative estimate; self-corrects after first use.
        self.last_stop_latency = 0.3

    def _settle_locked(self):
        """Caller must already hold self._lock. Waits out the minimum gap
        since the last transaction finished before starting a new one."""
        elapsed = time.time() - self._last_txn_time
        if elapsed < SETTLE_TIME:
            time.sleep(SETTLE_TIME - elapsed)

    def _write_with_retry_locked(self, fn) -> bool:
        """Retry a write a few times in place. Caller must already hold
        self._lock - this never acquires it, so it can be safely combined
        with other locked operations without deadlocking on Python's
        non-reentrant Lock."""
        for attempt in range(WRITE_ATTEMPTS):
            self._settle_locked()
            try:
                result = fn()
            except Exception:
                result = None
            self._last_txn_time = time.time()
            if result is not None and not result.isError():
                return True
            if attempt < WRITE_ATTEMPTS - 1:
                time.sleep(WRITE_RETRY_DELAY)
        return False

    def _write_with_retry(self, fn) -> bool:
        with self._lock:
            return self._write_with_retry_locked(fn)

    def _read_status_locked(self) -> dict:
        """Caller must already hold self._lock."""
        reg = None
        for attempt in range(WRITE_ATTEMPTS):
            self._settle_locked()
            try:
                reg = self.client.read_holding_registers(
                    STATUS_READ_START, STATUS_READ_COUNT, slave=self.slave_id
                )
            except Exception:
                reg = None
            self._last_txn_time = time.time()
            if reg is not None and not reg.isError():
                break
            if attempt < WRITE_ATTEMPTS - 1:
                time.sleep(WRITE_RETRY_DELAY)

        if reg is None or reg.isError():
            return {"connected": False}

        def reg_at(address):
            return reg.registers[address - STATUS_READ_START]

        packed = struct.pack(">HH", reg_at(REG_SPEED), reg_at(REG_SPEED + 1))
        rpm = struct.unpack(">f", packed)[0]
        running = bool(reg_at(REG_START_STOP))
        # Polarity confirmed backwards by physically watching the motor: 0
        # actually spins the opposite way from what "forward" is meant to be.
        direction_forward = reg_at(REG_DIRECTION) == 1

        return {
            "connected": True,
            "running": running,
            "forward": direction_forward,
            "rpm": round(rpm, 2),
        }

    def _set_run_state_verified(self, value: int, want_running: bool) -> bool:
        """
        Write REG_START_STOP once, then POLL status a few times to confirm
        it took effect - WITHOUT re-sending the write on each poll.

        Earlier this re-sent the whole write+settle-gap on every failed
        verification, which is safer against a lost write but means every
        retry round keeps the motor running for another ~0.3-0.5s while
        verification catches up - fine for a long run, but on a short
        dispense (1-2s) that overhead alone can nearly double the actual
        run time. Since the write itself already goes through
        _write_with_retry_locked's own retry logic, a second failed
        verification almost always means the pump's status register just
        hasn't caught up yet, not that the write was lost - so polling
        (cheap, no settle-gap-triggering write) is enough to confirm it
        without adding that extra motor-on time on every round.
        """
        with self._lock:
            self._write_with_retry_locked(
                lambda: self.client.write_register(REG_START_STOP, value, slave=self.slave_id)
            )
            for attempt in range(WRITE_ATTEMPTS):
                status = self._read_status_locked()
                if status.get("connected") and bool(status.get("running")) == want_running:
                    self.is_running = want_running
                    return True
                if attempt < WRITE_ATTEMPTS - 1:
                    time.sleep(WRITE_RETRY_DELAY)
        return False

    def start(self) -> bool:
        """
        Write 1 to register 1000, then VERIFY via read-back that the pump
        actually started. Without this, a silently-failed start write left
        callers timing a run window against a motor that was never moving.
        """
        return self._set_run_state_verified(1, want_running=True)

    def stop(self) -> bool:
        """
        Write 0 to register 1000, then VERIFY via read-back that the pump
        actually stopped.

        A write can come back reporting failure even though the pump
        physically executed it - the acknowledgement gets lost on the flaky
        wiring, not the command itself. Trusting the write's return value
        alone meant stop() could report failure while the motor kept
        spinning.
        """
        started = time.time()
        result = self._set_run_state_verified(0, want_running=False)
        self.last_stop_latency = time.time() - started
        return result

    def set_direction(self, forward: bool) -> bool:
        """Write register 1001: 1 = Forward, 0 = Reverse (confirmed by
        physically watching the motor - the opposite of what was assumed)."""
        value = 1 if forward else 0
        return self._write_with_retry(
            lambda: self.client.write_register(REG_DIRECTION, value, slave=self.slave_id)
        )

    def set_working_mode(self, mode: int) -> bool:
        """0 = Transferring (manual RPM control via REG_SPEED),
        1 = Dispensing (pump controls its own speed from Volume+Time)."""
        return self._write_with_retry(
            lambda: self.client.write_register(REG_WORKING_MODE, mode, slave=self.slave_id)
        )

    def set_speed(self, rpm: float) -> bool:
        """
        Speed is a 32-bit float, but Modbus registers are only 16 bits each.
        So a single float gets split across TWO registers (1002 and 1003).
        struct.pack does that splitting - it's just how the pump's datasheet
        says the float must be encoded (confirmed byte-for-byte against the
        doc's own worked example: 58.8 -> 42 6B 33 33).
        """
        packed = struct.pack(">f", rpm)  # ">f" = big-endian 32-bit float
        reg_high, reg_low = struct.unpack(">HH", packed)  # split into 2x 16-bit
        return self._write_with_retry(
            lambda: self.client.write_registers(
                REG_SPEED, [reg_high, reg_low], slave=self.slave_id
            )
        )

    def read_status(self) -> dict:
        """
        Read back the pump's current state. Useful so the UI shows what's
        REALLY happening on the pump, not just what we last told it to do.
        """
        with self._lock:
            return self._read_status_locked()
