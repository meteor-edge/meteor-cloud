#!/bin/sh
# MeteorHub: InfluxDB 3 Core with its admin token from the install form.
# The token is an admin token named after a short hash of it, so a new token from
# the form adds a new one; the old MeteorHub tokens are deleted once it works.
set -eu
token="$INFLUXDB_TOKEN"
unset INFLUXDB_TOKEN
name="meteorhub-$(printf '%s' "$token" | sha256sum | cut -c1-12)"
file=/tmp/meteorhub-admin-token.json
umask 077
printf '{"token": "%s", "name": "%s"}\n' "$token" "$name" > "$file"

(
  # Once the server answers with the new token (however long its start takes), the
  # file is removed and the older MeteorHub tokens deleted, again until none is left.
  # Tokens made by people on the device are left alone.
  export INFLUXDB3_AUTH_TOKEN="$token"
  while true; do
    if tokens="$(influxdb3 show tokens --format jsonl 2>/dev/null)"; then
      rm -f "$file"
      old="$(printf '%s' "$tokens" | grep -oE '"name":"meteorhub-[0-9a-f]{12}"' | cut -d'"' -f4 | grep -vx "$name")" || break
      for each in $old; do
        if influxdb3 delete token --token-name "$each" --yes >/dev/null; then
          echo "meteorhub: old token $each deleted"
        else
          echo "meteorhub: could not delete the old token $each, trying again" >&2
        fi
      done
    fi
    sleep 3
  done
) &

unset token
# Memory: InfluxDB sizes its caches from the machine's memory, not the container's
# limit (768 MB in app.toml), so they are set here.
exec influxdb3 serve \
  --node-id device \
  --object-store file \
  --data-dir /var/lib/influxdb3/data \
  --plugin-dir /plugins \
  --admin-token-file "$file" \
  --disable-authz health,ping \
  --disable-telemetry-upload \
  --exec-mem-pool-size 192MB \
  --force-snapshot-mem-size 192MB \
  --file-cache-size 64MB
