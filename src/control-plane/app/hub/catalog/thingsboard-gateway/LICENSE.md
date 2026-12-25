The ThingsBoard IoT Gateway is licensed under the Apache License 2.0:
https://github.com/thingsboard/thingsboard-gateway/blob/master/LICENSE

MeteorHub runs `thingsboard/tb-gateway` unmodified, with pinned copies of the Modbus
libraries it would otherwise install at start: pymodbus (BSD-3-Clause), pyserial and
pyserial-asyncio (BSD-3-Clause). Some other connectors of the image use LGPL-3.0 Python
libraries (asyncua, python-can), unmodified, which this app does not enable.
