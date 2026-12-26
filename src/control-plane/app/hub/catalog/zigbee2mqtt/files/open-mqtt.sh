#!/bin/sh
# MQTT for the local network, without a login: a second broker that is connected to the device's
# own one as Zigbee2MQTT's user. The device's own broker and the other apps' topics stay closed.
set -e
umask 077
# Mosquitto reads it as its own user, who may not read the app's folder on the device.
install -m 600 -o mosquitto -g mosquitto /meteor/open-mqtt.acl /mosquitto/config/open-mqtt.acl

cat > /tmp/mosquitto.conf <<EOF
global_max_connections 200
listener 1883
listener 9001
protocol websockets
allow_anonymous true
acl_file /mosquitto/config/open-mqtt.acl
# Kept messages come from the device's broker, which nobody here may write as.
check_retain_source false
log_dest stdout
log_type error
log_type warning
log_type notice

connection local
address mosquitto:1883
remote_username z2m
remote_password $ZIGBEE2MQTT_CONFIG_MQTT_PASSWORD
remote_clientid z2m-open-mqtt
notifications false
restart_timeout 5
# A command sent with the retain flag is not kept on the device's broker. This one forgets it when it
# restarts, and until then sends it again each time it reconnects.
bridge_outgoing_retain false
topic zigbee2mqtt/# both 1
topic homeassistant/# in 1
topic homeassistant/status out 1
EOF
exec mosquitto -c /tmp/mosquitto.conf
