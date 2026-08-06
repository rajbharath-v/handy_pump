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
from pymodbus.pdu.register_read_message import ReadHoldingRegistersResponse
import logging
import struct
import threading
import time

# Child of the root logger set up in main.py - propagates there
# automatically, no extra configuration needed here. These were previously
# silent `except Exception: pass`/`result = None` catches with no trace at
# all - fine for an ordinary "pump didn't answer in time" (expected,
# happens on every real disconnect), but it also meant a genuine bug (e.g.
# a missing dependency in the packaged .exe) would look IDENTICAL to a
# disconnected pump, with zero way to tell them apart after the fact.
log = logging.getLogger("modbus_pump")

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

    def _ensure_connected_locked(self):
        """Caller must already hold self._lock. pymodbus does NOT silently
        reopen the serial port on its own once it's closed/was never opened
        (e.g. the app started before the USB-RS485 adapter was plugged in,
        or a previous failed transaction left the handle dead) - without
        this, Check Connection could keep reporting "not connected" forever
        even after the cable is physically plugged back in, and the only
        way to recover was a full Settings -> Save & Reconnect (which
        builds an entirely new client). Checking client.connected is just a
        cheap attribute read, so this costs effectively nothing on the
        happy path where the port is already open. Wrapped in one broad
        try/except (covering the .connected read itself, not just
        .connect()) so that if this pymodbus version doesn't expose
        .connected the way expected, it degrades to "do nothing" instead
        of raising - an uncaught exception here would otherwise escape
        read_status() entirely and crash the whole status websocket, which
        would look to the user exactly like a real disconnect even though
        the pump was fine the whole time."""
        try:
            if not self.client.connected:
                self.client.connect()
        except Exception:
            log.warning("_ensure_connected_locked(): client.connect() raised", exc_info=True)

    def _write_with_retry_locked(self, fn, max_attempts: int = WRITE_ATTEMPTS) -> bool:
        """Retry a write a few times in place. Caller must already hold
        self._lock - this never acquires it, so it can be safely combined
        with other locked operations without deadlocking on Python's
        non-reentrant Lock."""
        for attempt in range(max_attempts):
            self._ensure_connected_locked()
            self._settle_locked()
            try:
                result = fn()
            except Exception:
                log.warning("_write_with_retry_locked(): write attempt %d raised", attempt + 1, exc_info=True)
                result = None
            self._last_txn_time = time.time()
            if result is not None and not result.isError():
                return True
            if attempt < max_attempts - 1:
                time.sleep(WRITE_RETRY_DELAY)
        return False

    def _write_with_retry(self, fn) -> bool:
        with self._lock:
            return self._write_with_retry_locked(fn)

    def _read_status_locked(self, max_attempts: int = WRITE_ATTEMPTS) -> dict:
        """Caller must already hold self._lock."""
        reg = None
        for attempt in range(max_attempts):
            self._ensure_connected_locked()
            self._settle_locked()
            try:
                reg = self.client.read_holding_registers(
                    STATUS_READ_START, STATUS_READ_COUNT, slave=self.slave_id
                )
            except Exception:
                log.warning("_read_status_locked(): read attempt %d raised", attempt + 1, exc_info=True)
                reg = None
            self._last_txn_time = time.time()
            if reg is not None and not reg.isError():
                break
            if attempt < max_attempts - 1:
                time.sleep(WRITE_RETRY_DELAY)

        if reg is None or reg.isError() or not isinstance(reg, ReadHoldingRegistersResponse):
            return {"connected": False}

        def reg_at(address):
            return reg.registers[address - STATUS_READ_START]

        packed = struct.pack(">HH", reg_at(REG_SPEED), reg_at(REG_SPEED + 1))
        rpm = struct.unpack(">f", packed)[0]
        running = bool(reg_at(REG_START_STOP))
        direction_forward = reg_at(REG_DIRECTION) == 1

        return {
            "connected": True,
            "running": running,
            "forward": direction_forward,
            "rpm": round(rpm, 2),
        }

    def _set_run_state_verified(self, value: int, want_running: bool) -> bool:
        with self._lock:
            self._write_with_retry_locked(
                lambda: self.client.write_register(REG_START_STOP, value, slave=self.slave_id),
                max_attempts=2,
            )
            for attempt in range(2):
                status = self._read_status_locked(max_attempts=1)
                if status.get("connected") and bool(status.get("running")) == want_running:
                    self.is_running = want_running
                    return True
                if attempt < 1:
                    time.sleep(WRITE_RETRY_DELAY)
        return False

    def start(self) -> bool:
        """
        Write 1 to register 1000, then VERIFY via read-back that the pump
        actually started. Without this, a silently-failed start write left
        callers timing a run window against a motor that was never moving.
        """
        with self._lock:
            self._write_with_retry_locked(
                lambda: self.client.write_register(REG_START_STOP, 1, slave=self.slave_id),
                max_attempts=3,
            )
            for attempt in range(3):
                status = self._read_status_locked(max_attempts=2)
                if status.get("connected") and status.get("running") is True:
                    self.is_running = True
                    return True
                if attempt < 2:
                    time.sleep(WRITE_RETRY_DELAY)
        return False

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
    def stop_fast_then_verify(self) -> bool:
        """Send the stop write immediately with minimal latency, then
        verify it landed - but the verification doesn't block/delay the
        physical stop command itself, only confirms it afterward."""
        with self._lock:
            ok = self._write_with_retry_locked(
                lambda: self.client.write_register(REG_START_STOP, 0, slave=self.slave_id),
                max_attempts=2,
            )
        # Verify after the fact - for logging/state, not timing
        status = self.read_status()
        if status.get("connected") and status.get("running") is False:
            self.is_running = False
        return ok
    def start_fast(self) -> bool:
        """Send the start write immediately with minimal latency, no
        confirmation polling. Used for suck-back, where the whole reversal
        window can be a fraction of a second - start()'s normal ~0.5-0.7s
        confirmation overhead alone is far longer than that, making any
        timing built on top of it meaningless (a 45-degree reversal was
        taking 3-4 full spins because the confirmation delay, not the
        actual sleep, was consuming the whole window)."""
        with self._lock:
            ok = self._write_with_retry_locked(
                lambda: self.client.write_register(REG_START_STOP, 1, slave=self.slave_id),
                max_attempts=2,
            )
        if ok:
            self.is_running = True
        return ok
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
