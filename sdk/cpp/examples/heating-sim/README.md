# Heating simulator (C++)

The C++ version of [the Python heating simulator](../../../python/examples/heating-sim/README.md): one heat pump per device, publishing `heating.metrics` every 10 s and `heating.events` when the compressor starts or stops, with one device-scoped credential per device. Same streams, fields and message ids as the Python one, and the same houses as the TypeScript one, so the console's App data charts look the same and no reading is stored twice.

## Run

You need a MeteorCloud stack (`make dev`, then `make seed`), the SDK's build dependencies ([README](../../README.md)), and the token files made by the Python example's `setup.sh`:

```bash
sdk/python/examples/heating-sim/setup.sh                      # application + 5 credentials in that folder's tokens/
cmake -S sdk/cpp -B build/cpp && cmake --build build/cpp -j --target heating-sim
build/cpp/heating-sim --tokens sdk/python/examples/heating-sim/tokens --backfill 24
```

| Variable or option | Default | Meaning |
| --- | --- | --- |
| `METEORCLOUD_ENDPOINT` | `http://localhost:8082` | The data API |
| `PUBLISH_INTERVAL_SECONDS` | `10` | Time between live readings |
| `FAULT` | off | `1`: device 5 is always in fault mode |
| `--tokens DIR` (`TOKENS_DIR`) | `tokens` | Folder of `<device_id>.token` files |
| `--devices N` | all | Simulate only the first N devices |
| `--backfill HOURS` | `0` | First publish this many past hours (at most 696) |
| `--backfill-step SECONDS` | `60` | Spacing of the past readings |

Stop with Ctrl+C. `sim.cpp` holds the heat pump model; `sim_test.cpp` checks it stays plausible and that its ids match the Python simulator's.
