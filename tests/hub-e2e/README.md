# MeteorHub end to end

`src/control-plane/tests/test_hub_e2e.py` installs the ThingsBoard gateway from MeteorHub through the API, then runs on Docker exactly what the device gets: the three stacks (local Mosquitto, bridge, gateway) from their stored bundles, with the Deploy's secrets in `.env` and the app token override the agent writes. A simulated Modbus device (`modbus_sim.py`) and a stand-in data API (`fake_data_api.py`) sit on the device's `meteor-local` network. The test passes when the machine's values arrive as `meteor.thing/v1` messages on `things.modbus.<machine>`.

The second test installs ChirpStack the same way. A simulated LoRaWAN gateway and sensor (`lorawan_sim.py`) sign in to ChirpStack with the install form's password, add a gateway, a device profile with a JavaScript decoder and an ABP sensor, then send real LoRaWAN 1.0.3 frames (encrypted, with MIC) to the gateway bridge over UDP. It passes when the decoded readings arrive on `things.lorawan.<DevEUI>`.

The third installs Telegraf with its OPC UA input against a simulated PLC (the OPC PLC image, MIT, test only). It passes when the nodes of the install form arrive on `things.opcua.<machine name>`.

The fourth installs Frigate with a camera address that does not answer, and passes when `admin` signs in on port 8971 with the install form's password and a wrong one is refused. It pulls the Frigate image (about 1.5 GB) from GHCR.

```bash
make hub-e2e    # builds the bridge and gateway images, needs Docker and the control-plane test database
```

It uses the device's real names (the `meteor-local` network, the `hub-…` projects), so after building the images it stops, without touching anything, on a Docker that already has MeteorHub apps or their volumes. The stand-in API checks only that the bridge sends the app token it was given.

It does not run `meteorcli` itself: the agent's part (the `meteor-local` network, `.env`, the override) is copied here and tested in the agent's own tests.
