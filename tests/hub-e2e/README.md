# MeteorHub end to end

`src/control-plane/tests/test_hub_e2e.py` installs the ThingsBoard gateway from MeteorHub through the API, then runs on Docker exactly what the device gets: the three stacks (local Mosquitto, bridge, gateway) from their stored bundles, with the Deploy's secrets in `.env` and the app token override the agent writes. A simulated Modbus device (`modbus_sim.py`) and a stand-in data API (`fake_data_api.py`) sit on the device's `meteor-local` network. The test passes when the machine's values arrive as `meteor.thing/v1` messages on `things.modbus.<machine>`.

```bash
make hub-e2e    # builds the bridge and gateway images, needs Docker and the control-plane test database
```

It does not run `meteorcli` itself: the agent's part (the `meteor-local` network, `.env`, the override) is copied here and tested in the agent's own tests.
