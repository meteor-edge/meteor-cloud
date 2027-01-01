# Node-RED

Build flows in the browser: read what the device's other apps publish on the local broker (Zigbee, Z-Wave, LoRaWAN, Modbus readings), transform it, and act on it, for example switch a relay or call an HTTP API.

## What you need

- A 64-bit device (amd64 or arm64; Node-RED 5 has no 32-bit ARM image) and about 256 MB of memory.
- The password for the editor's user `admin`, set in the install form.

## Using the local broker

Add an MQTT broker node with server `mosquitto`, port `1883`, user `${LOCAL_MQTT_USER}` and password `${LOCAL_MQTT_PASSWORD}`. Node-RED fills these in from the environment, so the password is never typed or stored in a flow. Flows may read every topic and write under `nodered/`.

## What is tested

- In CI: the app renders and passes the catalog checks.
- The image is run with these settings: the editor refuses requests without a login, accepts the form's password and refuses a wrong one, and an MQTT node with `${LOCAL_MQTT_USER}` and `${LOCAL_MQTT_PASSWORD}` signs in to a password-protected Mosquitto. A flow's HTTP and WebSocket endpoints ask for the login.
- On real devices: not yet. The app stays **beta** until it is.

## Notes

- Installs the local broker with it.
- The flows' HTTP and WebSocket endpoints (`http in` and `websocket in` nodes) ask for the same login as the editor (HTTP basic auth, user `admin`). Dashboard nodes you install bring their own web sockets: check that they ask for a login.
- Port 1880 is also open on the device's own network, without encryption. Use the web address (HTTPS) to sign in from a network you do not trust.
- Whoever can edit flows can run programs in the app's container, and can so also find the form password and the broker login.
- Flows, installed nodes and their credentials stay in the app's data on the device. Uninstalling with data deleted removes them.
- Sending flow results to MeteorCloud comes later.
