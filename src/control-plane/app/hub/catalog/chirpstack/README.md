# ChirpStack (LoRaWAN)

A LoRaWAN network server on the device. Your LoRaWAN gateways send to it, it decodes each sensor's frames, and every sensor becomes a thing in MeteorCloud with its own stream, `things.lorawan.<DevEUI>`, under App data. Readings come with the radio details (signal strength, SNR, frame counter) and battery level when the sensor reports it.

## What you need

- One or more LoRaWAN gateways whose packet forwarder (Semtech UDP) sends to this device's address, port **1700/udp**. The device can also be the gateway (a concentrator card running a packet forwarder that sends to `127.0.0.1`).
- The region your gateways and sensors use (EU868, US915 and others).
- About 512 MB of memory for ChirpStack, its database (PostgreSQL) and its cache (Valkey).

## Adding gateways and sensors

Open the app's web page from Installed apps (give it a web address when you install it) and sign in as `admin` with the password from the install form. Add your gateway (its gateway ID), a device profile with the sensor's decoder (a JavaScript codec, often from the sensor's maker), an application, and the sensor (OTAA keys or ABP). What the decoder returns becomes the thing's values in MeteorCloud; without a decoder, the raw payload is sent as `data` (base64).

## What is tested

- Without hardware, in CI: MeteorHub installs ChirpStack through the API and runs the stacks the device gets on Docker. A simulated gateway and sensor (`tests/hub-e2e/lorawan_sim.py`) sign in with the form password, add a gateway, a device profile with a decoder and an ABP sensor, and send real LoRaWAN frames over UDP. The test passes when the decoded readings arrive on the sensor's stream.
- The bridge's golden tests use events recorded from that run.
- With real gateways and sensors: not yet. The app stays **beta** until it is.

## Notes

- Installs the local broker and the MeteorCloud Bridge with it.
- If you give the account `admin` another name on ChirpStack's web page, change its password there too: the install form then no longer sets it.
- One region per install. The web page asks you to sign in again after ChirpStack restarts (its login tokens are signed with a new random secret at each start). ChirpStack's own data (gateways, sensors, keys) stays in its database on the device: uninstall with data deleted removes it.
- Sending downlinks to sensors from MeteorCloud comes later; use ChirpStack's web page or API for now.
