"""
check_status.py

Standalone check: is the motor running or stopped right now?
Does NOT start the full app - just connects, reads once, and prints.

Run with: python check_status.py
Edit PORT below if Device Manager shows a different COM number.
"""

from pymodbus.client import ModbusSerialClient
from modbus_pump import Pump

PORT = "COM9"   # check Device Manager -> Ports (COM & LPT) if this doesn't work
SLAVE_ID = 1

client = ModbusSerialClient(
    port=PORT, baudrate=9600, parity="E", stopbits=1, bytesize=8, timeout=1.5,
)
client.connect()

pump = Pump(client, SLAVE_ID)
status = pump.read_status()

if not status.get("connected"):
    print(f"NOT CONNECTED - could not read from the pump on {PORT}.")
else:
    state = "RUNNING" if status["running"] else "STOPPED"
    direction = "Clockwise" if status["forward"] else "Anticlockwise"
    print(f"Motor is: {state}")
    print(f"Direction: {direction}")
    print(f"Speed setpoint: {status['rpm']} rpm")

client.close()
