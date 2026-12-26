# Z-Wave JS UI

Includes Z-Wave sensors, switches, thermostats and meters through a USB Z-Wave stick on the device, and sends their readings to MeteorCloud. Each Z-Wave node becomes a thing with its own stream, `things.zwave.<node id>`, under App data, with units (°C, W, kWh) where the device gives them.

## What you need

- A USB Z-Wave stick (a 500 or 700/800 series controller), plugged into the device.
- A device type whose Host access settings allow the stick under Devices, for example `/dev/serial/by-id/*` or `/dev/ttyUSB*`.

## Including devices

Open the app's web page from Installed apps (give it a web address when you install it), sign in as `admin` with the password from the install form, and use **Manage nodes, Include**. Z-Wave JS UI keeps the network's security keys in its own store on the device: back them up from its settings before you reflash the device.

## What is tested

- Without hardware, in CI: the bridge's golden tests turn recorded Z-Wave JS UI messages (values with units, node status, node info) into thing messages, and the app renders and passes the catalog checks.
- The settings script is run against the image: it sets the broker, the topics and the login, and keeps the rest of the store.
- With a real stick: not yet. The app stays **beta** until it is.

## Notes

- Installs the local broker and the MeteorCloud Bridge with it.
- MeteorHub sets the MQTT and topic settings at every start; change other settings in Z-Wave JS UI as usual.
- The login for the local broker is in the app's own settings file on the device, because Z-Wave JS UI reads it only there. Treat a copy of its store as a secret.
- Sending commands to Z-Wave devices from MeteorCloud comes later.
