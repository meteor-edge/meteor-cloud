#!/bin/sh
# MeteorHub: set the owner login from the install form, then start Home Assistant
# as its image does. The web page opens only after this, so nobody else can
# create the owner account.
set -eu
# On the device's own network nothing else refuses a taken port: the health check
# and the web address would reach the other program instead.
python3 - <<'PY'
import socket, sys
probe = socket.socket()
probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    probe.bind(("", 8123))
except OSError:
    sys.exit("meteorhub: port 8123 of the device is used by another program. Stop it, then install again.")
PY
python3 /meteor/meteor_owner.py
# Home Assistant and its integrations never see the passwords.
unset WEB_PASSWORD LOCAL_MQTT_PASSWORD
exec /init
