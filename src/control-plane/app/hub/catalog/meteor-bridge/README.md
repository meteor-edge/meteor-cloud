# MeteorCloud Bridge

Takes the data that protocol apps on the device publish on the local broker and sends it to MeteorCloud, where it appears under App data and on the event stream. It is installed with the first app that sends data.

- Each thing (a PLC, a sensor) gets its own stream: `things.<protocol>.<thing>`.
- While the device is offline, data waits on disk (up to 512 MB, oldest dropped first) and is sent when the connection is back. Nothing is sent twice.
- It talks only to the data API over HTTPS with the device's own app token. It never opens a port.

Source and settings: `src/device-plane/bridge/README.md`.
