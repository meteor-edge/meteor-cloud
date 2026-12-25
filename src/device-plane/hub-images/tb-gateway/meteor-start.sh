#!/bin/sh
# MeteorHub: the gateway rewrites its config files, so the read-only files the
# platform renders (/meteor/config) are copied into its config folder on every start.
set -eu
CONF=/thingsboard_gateway/config
if [ ! -f "$CONF/.firstlaunch" ]; then
    cp -r /default-config/config/* "$CONF/"
    cp -r /default-config/extensions/* /thingsboard_gateway/extensions/
    touch "$CONF/.firstlaunch"
fi
if [ -d /meteor/config ]; then
    cp /meteor/config/*.json "$CONF/"
fi
# The gateway asks the bridge for its session limits once, right after it
# connects, and sends nothing until it gets an answer. On a first install the
# bridge may not be reading the local broker yet (its subscription does not
# exist, so the broker drops the question): wait for it, at most two minutes.
python - <<'PY' || true
import json, os, time, urllib.request
url = os.environ.get("METEOR_BRIDGE_STATUS_URL", "http://bridge:8080/status")
deadline = time.monotonic() + 120
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            if json.load(r).get("local_broker_up"):
                break
    except Exception:
        pass
    time.sleep(1)
else:
    print("MeteorHub: the bridge is not reading the local broker yet; starting anyway", flush=True)
PY
exec python /thingsboard_gateway/tb_gateway.py
