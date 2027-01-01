# ThingsBoard IoT Gateway

Reads values from machines and PLCs over **Modbus TCP** and sends them to MeteorCloud. Each machine becomes a thing with its own stream, `things.modbus.<machine name>`, under App data.

## What you need

- A PLC or meter that the device can reach over the network (Modbus TCP, port 502 by default).
- The register map from the machine's manual: address, type and scale of each value.

## What is tested

- Without hardware, in CI: a simulated Modbus device (pymodbus) is read by this gateway, and the values arrive in MeteorCloud.
- On real PLCs: not yet. The app stays **beta** until it is.

## Notes

- Installs the local broker and the MeteorCloud Bridge with it.
- The gateway runs with remote configuration off: you change its settings in MeteorCloud, not in ThingsBoard.
- Other connectors of the gateway (OPC UA, BACnet, serial Modbus) come in later versions of this app.
