# Zigbee2MQTT

Pairs Zigbee sensors, plugs, lights and switches through a USB Zigbee stick on the device, and sends their readings to MeteorCloud. Each Zigbee device becomes a thing with its own stream, `things.zigbee.<IEEE address>`, under App data. Its Zigbee2MQTT name is the thing's name, so renaming it keeps its history.

## What you need

- A USB Zigbee stick that Zigbee2MQTT supports (https://www.zigbee2mqtt.io/guide/adapters/), plugged into the device.
- A device type whose Host access settings allow the stick under Devices, for example `/dev/serial/by-id/*` or `/dev/ttyUSB*`.

## Pairing

Open the app's web page from Installed apps (give it a web address when you install it), sign in with the password from the install form, and press **Permit join**.

## MQTT on the local network

Choose **Open, without a login** at **MQTT on the local network** in the install form or in the app's Settings, and other devices and tools can use Zigbee2MQTT directly:

- MQTT: `<device's address>:1883`; MQTT over WebSocket: `ws://<device's address>:9001`. Both ports must be free on the device.
- They read `zigbee2mqtt/#` and Home Assistant's discovery messages (`homeassistant/…/config`), and write `zigbee2mqtt/<name>/set`, `/set/<attribute>` and `/get`. A device whose name has more than two slashes can be read but not switched here.
- For a Home Assistant elsewhere on the network, add its MQTT integration with the device's address and port 1883, without a login. It then finds the Zigbee devices by itself.
- After you close it, look at the app's state under Installed apps. **Rolled back** means that the new settings did not start: the device went back to the earlier ones, and the ports are open again.
- Pairing, renaming, backups and Zigbee2MQTT's own settings stay on the web page, behind its password.
- It is not encrypted. Anyone who can reach the device, on any of its networks, and any web page opened there can read the sensors and send the devices every command Zigbee2MQTT knows: open a lock, reset a plug. Keep it closed on a network you share with people you don't trust and on a device with a public address.

## What is tested

- Without hardware, in CI: the bridge's golden tests turn recorded Zigbee2MQTT messages (device list, readings, availability, join events) into thing messages, and the app renders and passes the catalog checks.
- The image starts with these settings and stops with "No valid USB adapter found" when no stick is there.
- The open MQTT ports with real Mosquitto brokers: reading, switching, and what is refused.
- With a real stick: it starts and one sensor's readings arrive. The app stays **beta** until more is tried.

## Notes

- The open ports are a small Mosquitto of this app. The device's own broker still asks every app for its login.
- Installs the local broker and the MeteorCloud Bridge with it.
- Home Assistant from MeteorHub on the same device finds the paired devices by itself, through the local broker. Readings and availability go to MeteorCloud; sending commands to Zigbee devices from MeteorCloud comes later.
- Network sticks (`tcp://…`) are not offered yet.
