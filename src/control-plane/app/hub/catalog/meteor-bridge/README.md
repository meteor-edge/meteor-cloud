# MeteorCloud Bridge

Takes the data that protocol apps on the device publish on the local broker and sends it to MeteorCloud, where it appears under App data and on the event stream. It is installed with the first app that sends data.

- Each thing (a PLC, a sensor) gets its own stream: `things.<protocol>.<thing>`.
- While the device is offline, data waits on disk (up to 512 MB, oldest dropped first) and is sent when the connection is back. Data older than 30 days is dropped. A reading sent again is stored once; only one without a time of its own can be stored twice after a restart.
- It sends to MeteorCloud only through the agent on the device, which uses HTTPS, with the app's own token. It publishes no port on the device.

Source and settings: `src/device-plane/bridge/README.md`.
