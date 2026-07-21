"""
Absolute minimum test: connect, read once, print result, done.
No retries, no locks, no threading - just to see raw pymodbus behavior.

BEFORE RUNNING:
1. Close main.py completely (Ctrl+C) - only one process can hold the COM port.
2. Set PORT below to match your adapter's COM port (check Device Manager > Ports).
3. Set SLAVE_ID if your pump isn't address 1.
"""

from pymodbus.client import ModbusSerialClient

PORT = "COM9"      # <-- change to your actual port
BAUDRATE = 9600
PARITY = "E"
SLAVE_ID = 1

client = ModbusSerialClient(
    port=PORT,
    baudrate=BAUDRATE,
    parity=PARITY,
    stopbits=1,
    bytesize=8,
    timeout=1.0,      # generous timeout, no guessing
)

print(f"Opening {PORT} ...")
opened = client.connect()
print(f"client.connect() -> {opened}")

if not opened:
    print("Could not open the serial port itself. Check port name / cable / driver.")
else:
    print("Reading registers 1000-1003 (start/stop, direction, speed) ...")
    result = client.read_holding_registers(1000, 4, slave=SLAVE_ID)

    print(f"raw result object: {result}")
    print(f"type(result): {type(result)}")

    if result is None:
        print("-> Got None. No response at all (timeout).")
    elif result.isError():
        print(f"-> Got an error response: {result}")
    else:
        print(f"-> SUCCESS. registers = {result.registers}")

client.close()
print("Done.")