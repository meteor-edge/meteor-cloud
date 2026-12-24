#!/bin/sh
# MeteorHub: Uptime Kuma with its login set from the install form before its web
# page opens to the network (its first visitor would otherwise create the account).
set -eu
cd /app
rm -f /tmp/meteorhub-ready
mkdir -p data
# SQLite on the device: no "choose a database" page either.
[ -f data/db-config.json ] || printf '{"type": "sqlite"}\n' > data/db-config.json
pw="$WEB_PASSWORD"
unset WEB_PASSWORD

status=0
WEB_PASSWORD="$pw" node /meteor/meteor_owner.js check || status=$?
if [ "$status" -eq 3 ]; then
  # 1. Make or migrate the database with the web page on this container only.
  UPTIME_KUMA_HOST=127.0.0.1 node server/server.js &
  pid=$!
  tries=0
  until curl -fsS -o /dev/null http://127.0.0.1:3001/api/entry-page 2>/dev/null; do
    tries=$((tries + 1))
    if [ "$tries" -ge 120 ] || ! kill -0 "$pid" 2>/dev/null; then
      echo "meteorhub: Uptime Kuma did not start" >&2
      kill -TERM "$pid" 2>/dev/null || true
      exit 1
    fi
    sleep 2
  done
  kill -TERM "$pid"
  wait "$pid" || true
  # 2. The login; stop (and restart) rather than open a page anyone can claim.
  WEB_PASSWORD="$pw" node /meteor/meteor_owner.js set
elif [ "$status" -ne 0 ]; then
  exit "$status"
fi
unset pw

# 3. Run with the web page on the network (published by the stack).
touch /tmp/meteorhub-ready  # the health check: passes only from here on
exec node server/server.js
