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
exec python /thingsboard_gateway/tb_gateway.py
