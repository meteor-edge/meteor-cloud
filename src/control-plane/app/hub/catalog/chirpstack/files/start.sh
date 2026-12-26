#!/bin/sh
# MeteorHub: starts ChirpStack with the web page login (user admin) set to the
# password from the install form. ChirpStack's database starts with admin/admin,
# so the API is opened to the network only once the password is set.
set -eu
rm -f /tmp/meteorhub-ready

# Signs ChirpStack's login tokens: random at every start, never shared between
# devices (signing in again after a restart is the only cost).
CHIRPSTACK_API_SECRET="$(head -c 32 /dev/urandom | sha256sum | cut -d' ' -f1)"
export CHIRPSTACK_API_SECRET

umask 077
pwfile="$(mktemp -p /dev/shm)"  # memory, never the container's disk
printf '%s' "$WEB_PASSWORD" > "$pwfile"
unset WEB_PASSWORD

# 1. Migrate the database with the API on this container only.
CHIRPSTACK_API_BIND="127.0.0.1:8080" chirpstack -c /etc/chirpstack &
pid=$!
tries=0
until nc -z 127.0.0.1 8080 2>/dev/null; do
  tries=$((tries + 1))
  if [ "$tries" -ge 150 ] || ! kill -0 "$pid" 2>/dev/null; then
    echo "meteorhub: ChirpStack did not start" >&2
    kill -TERM "$pid" 2>/dev/null || true
    rm -f "$pwfile"
    exit 1
  fi
  sleep 2
done
kill -TERM "$pid"
wait "$pid" || true

# 2. Set the password; stop (and restart) rather than run with admin/admin. Without an
# account named admin (renamed on the web page) there is no such login to close.
if said="$(chirpstack -c /etc/chirpstack set-password -e admin -p "$pwfile" 2>&1)"; then
  echo "meteorhub: admin password set"
elif printf '%s' "$said" | grep -q "Object does not exist (id: admin)"; then
  echo "meteorhub: no account is named admin any more, its password stays as it is"
else
  printf '%s\n' "$said" "meteorhub: could not set the admin password, stopping" >&2
  rm -f "$pwfile"
  exit 1
fi
rm -f "$pwfile"

# 3. Run with the API on the network (published by the stack).
export CHIRPSTACK_API_BIND="0.0.0.0:8080"
touch /tmp/meteorhub-ready  # the health check: passes only from here on
exec chirpstack -c /etc/chirpstack
