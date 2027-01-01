"""A simulated Modbus TCP device for MeteorHub tests, so no PLC is needed.

Holding and input registers from address 0: temperature x10 (215), humidity x10 (450),
power in W (1200). Listens on port 5020.
"""

import asyncio

from pymodbus.datastore import ModbusDeviceContext, ModbusSequentialDataBlock, ModbusServerContext
from pymodbus.server import StartAsyncTcpServer

VALUES = [215, 450, 1200, 0, 0, 0, 0, 0, 0, 0]

# pymodbus 3.16 numbers a block from 1 for protocol address 0.
device = ModbusDeviceContext(
    hr=ModbusSequentialDataBlock(1, list(VALUES)),
    ir=ModbusSequentialDataBlock(1, list(VALUES)),
)
asyncio.run(StartAsyncTcpServer(context=ModbusServerContext(devices=device), address=("0.0.0.0", 5020)))
