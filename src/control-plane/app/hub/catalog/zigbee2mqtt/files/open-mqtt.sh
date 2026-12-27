#!/bin/sh
# MQTT for the local network, without a login: a second broker that is connected to the device's
# own one as Zigbee2MQTT's user. The device's own broker and the other apps' topics stay closed.
set -e
umask 077
# Mosquitto reads it as its own user, who may not read the app's folder on the device.
install -m 600 -o mosquitto -g mosquitto /meteor/open-mqtt.acl /mosquitto/config/open-mqtt.acl

cat > /tmp/mosquitto.conf <<EOF
global_max_connections 200
max_queued_messages 1000
max_queued_bytes 4194304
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
restart_timeout 5
notifications_local_only true
# Nothing waits for the other side while the connection is down, and no command is kept there.
cleansession true
local_cleansession true
bridge_outgoing_retain false
topic zigbee2mqtt/# in 1
topic homeassistant/+/+/config in 1
topic homeassistant/+/+/+/config in 1
topic homeassistant/status out 1
$(sed -n 's|^topic write \(zigbee2mqtt/.*\)|topic \1 out 1|p' /meteor/open-mqtt.acl)
EOF

# Mosquitto sends the commands it was asked to keep (the retain flag) again after every reconnect. So
# when the connection is lost it stops, Compose starts it again, and an old command is forgotten.
while sleep 2; do
  mosquitto_sub -h 127.0.0.1 -t '$SYS/broker/connection/+/state' | while read -r state; do
    if [ "$state" = 1 ]; then connected=1; elif [ "$connected" = 1 ]; then kill 1; fi
  done
done 2>/dev/null &
exec mosquitto -c /tmp/mosquitto.conf
