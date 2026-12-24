# Zigbee2MQTT

Pairs Zigbee sensors, plugs, lights and switches through a USB Zigbee stick on the device, and sends their readings to MeteorCloud. Each Zigbee device becomes a thing with its own stream, `things.zigbee.<IEEE address>`, under App data. Its Zigbee2MQTT name is the thing's name, so renaming it keeps its history.

## What you need

- A USB Zigbee stick that Zigbee2MQTT supports (https://www.zigbee2mqtt.io/guide/adapters/), plugged into the device.
- A device type whose Host access settings allow the stick under Devices, for example `/dev/serial/by-id/*` or `/dev/ttyUSB*`.

## Pairing

Open the app's web page from Installed apps (give it a web address when you install it), sign in with the password from the install form, and press **Permit join**.

## What is tested

- Without hardware, in CI: the bridge's golden tests turn recorded Zigbee2MQTT messages (device list, readings, availability, join events) into thing messages, and the app renders and passes the catalog checks.
- The image starts with these settings and stops with "No valid USB adapter found" when no stick is there.
- With a real stick: not yet. The app stays **beta** until it is.

## Notes

- Installs the local broker and the MeteorCloud Bridge with it.
- Home Assistant from MeteorHub on the same device finds the paired devices by itself, through the local broker. Readings and availability go to MeteorCloud; sending commands to Zigbee devices from MeteorCloud comes later.
- Network sticks (`tcp://…`) are not offered yet.
