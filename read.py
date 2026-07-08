# from pymodbus.client import ModbusSerialClient
# import time

# client = ModbusSerialClient(
#     port="COM9", baudrate=9600,
#     parity="E", stopbits=1,
#     bytesize=8, timeout=2
# )
# client.connect()

# while True:
#     result = client.read_holding_registers(
#         address=1008, count=1, slave=1
#     )
#     if not result.isError():
#         val = result.registers[0]
#         print("RUNNING" if val == 1 else "STOPPED")
#     else:
#         print("No response")
#     time.sleep(1)



# from pymodbus.client import ModbusSerialClient
# import time

# def read_status():
#     client = ModbusSerialClient(
#         port="COM9", baudrate=9600,
#         parity="E", stopbits=1,
#         bytesize=8, timeout=2
#     )
#     client.connect()
#     time.sleep(0.2)
#     result = client.read_holding_registers(
#         address=1008, count=1, slave=1
#     )
#     client.close()
#     return result

# print("Waiting for motor to stop...")

# while True:
#     result = read_status()

#     if result.isError():
#         print("No response — retrying...")
#     else:
#         val = result.registers[0]
#         if val == 0:
#             print("Motor STOPPED — 150 mL filled!")
#             print("Safe to start next activity.")
#             break
#         else:
#             print("Motor still RUNNING...")

#     time.sleep(0.5)


from pymodbus.client import ModbusSerialClient
import struct

client = ModbusSerialClient(
    port="COM12", baudrate=9600,
    parity="E", stopbits=1,
    bytesize=8, timeout=2
)
client.connect()

# Read 2 registers starting from 1002
# (speed is 4 bytes = 2 registers)
result = client.read_holding_registers(
    address=1002, count=2, slave=1
)

if result.isError():
    print("No response")
else:
    r = result.registers

    # Decode float
    raw   = struct.pack(">HH", r[0], r[1])
    speed = struct.unpack(">f", raw)[0]

    print("Speed:", round(speed, 1), "RPM")

client.close()