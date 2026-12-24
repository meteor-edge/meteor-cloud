# Telegraf

Reads machines over OPC UA, and the device's own CPU, memory and load if you like, and sends them to MeteorCloud through the local broker and the MeteorCloud Bridge. It can also keep a copy in InfluxDB 3 Core on the device.

## What you need

- MeteorCloud Bridge and the local broker (installed with it).
- For OPC UA: the server's address (`opc.tcp://host:port`), reachable from the device, and the nodes to read: namespace index, identifier type and identifier, as shown by any OPC UA browser (`ns=3;s=Temperature`).
- For a copy on the device: InfluxDB 3 Core from MeteorHub on the same device, and its admin token.

## In MeteorCloud

- OPC UA values arrive in the stream `things.opcua.<machine name>`, one value per row of the form, named as in its Name column.
- The device's metrics arrive as the thing `device` in `things.system.device` (CPU use, memory, load).

## What is tested

- In CI: the app renders and passes the catalog checks; the bridge profile is tested with messages recorded from this Telegraf.
- The image is run with these settings against a simulated OPC UA server: the values reach the local broker, and the copy is written to InfluxDB 3 Core.
- On real devices and PLCs: not yet. The app stays **beta** until it is.

## Notes

- Security "Sign and encrypt" uses a self-signed certificate that Telegraf makes at each start; a server that checks client certificates must trust it.
- Telegraf has no web page.
