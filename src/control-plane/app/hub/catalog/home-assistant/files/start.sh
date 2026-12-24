#!/bin/sh
# MeteorHub: set the owner login from the install form, then start Home Assistant
# as its image does. The web page opens only after this, so nobody else can
# create the owner account.
set -eu
python3 /meteor/meteor_owner.py
# Home Assistant and its integrations never see the passwords.
unset WEB_PASSWORD LOCAL_MQTT_PASSWORD
exec /init
