"""
Watches the pump's running flag AND reported speed together, to see
whether the speed register reflects live motor speed or just holds
the last commanded setpoint regardless of running state.

Run with main.py CLOSED.
"""

import time
import struct
from pymodbus.client import ModbusSerialClient

PORT = "COM9"
SLAVE_ID = 1
RPM = 400
RUN_SECONDS = 1.44

REG_SPEED = 1002
REG_START_STOP = 1000
REG_DIRECTION = 1009
STATUS_READ_START = 1000
STATUS_READ_COUNT = 4

client = ModbusSerialClient(
    port=PORT, baudrate=9600, parity="E",
    stopbits=1, bytesize=8, timeout=1.0,
)

if not client.connect():
    print("FAILED to open port.")
    exit()

def read_status():
    reg = client.read_holding_registers(STATUS_READ_START, STATUS_READ_COUNT, slave=SLAVE_ID)
    if reg is None or reg.isError():
        return None, None
    running_flag = reg.registers[0]
    packed = struct.pack(">HH", reg.registers[2], reg.registers[3])
    rpm = struct.unpack(">f", packed)[0]
    return running_flag, rpm

packed = struct.pack(">f", float(RPM))
reg_high, reg_low = struct.unpack(">HH", packed)
client.write_registers(REG_SPEED, [reg_high, reg_low], slave=SLAVE_ID)
client.write_register(REG_DIRECTION, 1, slave=SLAVE_ID)

print("--- STARTING ---")
t0 = time.time()
client.write_register(REG_START_STOP, 1, slave=SLAVE_ID)
for i in range(30):
    running_flag, rpm = read_status()
    print(f"[{time.time()-t0:.3f}s] running={running_flag}  reported RPM = {rpm}")
    if running_flag == 1:
        print(">>> Running flag confirms ON <<<")
        break
    time.sleep(0.1)

print(f"\nRunning at speed for {RUN_SECONDS}s...")
time.sleep(RUN_SECONDS)

print("--- STOPPING ---")
t1 = time.time()
client.write_register(REG_START_STOP, 0, slave=SLAVE_ID)
for i in range(30):
    running_flag, rpm = read_status()
    print(f"[{time.time()-t1:.3f}s] running={running_flag}  reported RPM = {rpm}")
    if running_flag == 0:
        print(">>> Running flag confirms OFF <<<")
        break
    time.sleep(0.1)

client.close()
print("\nDone.")