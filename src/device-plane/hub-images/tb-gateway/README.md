# MeteorHub image: ThingsBoard IoT gateway

`thingsboard/tb-gateway` (Apache-2.0) with two changes, so it runs offline on a device:

- The Modbus libraries are installed at build time with pinned hashes. The upstream image
  would `pip install` them from the internet at its first start.
- `meteor-start.sh` copies the config the platform renders (`/meteor/config/*.json`,
  mounted read-only) into the gateway's config folder on every start, because the gateway
  writes to its config files.

Published as `ghcr.io/meteor-edge/meteorcloud-hub-tb-gateway` with each release (`images.yml`).
When the catalog moves to a new upstream version, update the `FROM` line and the
connector's required `pymodbus` version together.
