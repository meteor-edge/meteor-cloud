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
# exist, so the broker drops the question): wait for it. Until then the container is
# not healthy, so a Deploy without a working bridge fails instead of losing the data.
python - <<'PY'
import json, os, time, urllib.request
url = os.environ.get("METEOR_BRIDGE_STATUS_URL", "http://bridge:8080/status")
tries = 0
while True:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            if json.load(r).get("local_broker_up"):
                break
    except Exception:
        pass
    if tries % 30 == 0:
        print("MeteorHub: waiting for the bridge to read the local broker", flush=True)
    tries += 1
    time.sleep(1)
PY
exec python /thingsboard_gateway/tb_gateway.py
