from pymodbus.client import ModbusSerialClient

client = ModbusSerialClient(
    port="COM9", baudrate=9600,
    parity="E", stopbits=1,
    bytesize=8, timeout=2
)
client.connect()

result = client.read_holding_registers(
    address=1008, count=1, slave=1
)

if result.isError():
    print("No response")
else:
    val = result.registers[0]
    if val == 1:
        print("Motor is RUNNING")
    elif val == 0:
        print("Motor is STOPPED")

client.close()