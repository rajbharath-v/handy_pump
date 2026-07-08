from pymodbus.client import ModbusSerialClient
import struct, time

client = ModbusSerialClient(
    port="COM9", baudrate=9600,
    parity="", stopbits=1,
    bytesize=8, timeout=2
)
client.connect()

while True:
    result = client.read_holding_registers(
        address=1000, count=4, slave=1
    )
    
    r = result.registers

    # Status
    status = "RUNNING" if r[0] == 1 else "STOPPED"
    
    # Direction
    direction = "FORWARD" if r[1] == 0 else "REVERSE"
    
    # Speed
    raw   = struct.pack(">HH", r[2], r[3])
    speed = struct.unpack(">f", raw)[0]

    print(f"Status: {status}  |  Direction: {direction}  |  Speed: {round(speed,1)} RPM")

    time.sleep(1)