#!/bin/sh
# MeteorHub: Frigate with its admin login from the install form. Frigate makes the
# user admin with a random password at its first start; meteor_owner.py then sets
# the form's password through Frigate's internal API (port 5000, never published).
set -eu
WEB_PASSWORD="$WEB_PASSWORD" python3 /meteor/meteor_owner.py &
unset WEB_PASSWORD
exec /init
