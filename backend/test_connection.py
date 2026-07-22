"""
test_connection.py

Run this FIRST, before anything else. It just checks:
1. Can Python open the serial port at all?
2. Can it successfully talk to the pump over Modbus?

Run it with: python test_connection.py
"""

from pymodbus.client import ModbusSerialClient
from modbus_pump import Pump

# --- EDIT THESE TWO LINES FOR YOUR SETUP ---
COM_PORT = "COM9"      # check Device Manager (Windows) for your IFD6500's port
SLAVE_ID = 1           # pump's Modbus address, usually 1 for the first pump
# --------------------------------------------

client = ModbusSerialClient(
    port=COM_PORT,
    baudrate=9600,      # must match the pump's own settings (check its Communication menu)
    parity="E",         # Even parity - matches what you used in the old project
    stopbits=1,
    bytesize=8,
    timeout=1,
)

print(f"Opening {COM_PORT}...")
connected = client.connect()

if not connected:
    print("FAILED to open the serial port.")
    print("- Check the COM port number in Device Manager")
    print("- Check nothing else (old project, Arduino IDE) has it open")
else:
    print("Serial port opened OK. Now testing Modbus communication...")
    pump = Pump(client, SLAVE_ID)
    mode_reg = client.read_holding_registers(1020, 1, slave=SLAVE_ID)
    print("Working mode register (1020):", mode_reg.registers if not mode_reg.isError() else "ERROR")
    print("(0 = Transferring/software control, 1 = Dispensing/pump's own program)")
    status = pump.read_status()
    print("Pump status:", status)

    if status.get("connected"):
        print("SUCCESS - the pump answered correctly.")
    else:
        print("Serial port opened, but the pump did NOT respond.")
        print("- Check slave ID matches the pump's Communication settings")
        print("- Check baudrate/parity matches the pump's Communication settings")
        print("- Check RS485 wiring (A/B not swapped)")

    client.close()
