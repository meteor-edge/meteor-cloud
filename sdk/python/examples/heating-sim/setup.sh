#!/usr/bin/env bash
# Prepares the heating simulator: the "heating-sim" application and one device-scoped
# credential per device, written to ./tokens/<device_id>.token (mode 600).
#
#   ./setup.sh                      # seed user on http://localhost:8000
#   API=https://cloud.example.com/api/v1 TOKEN=<user access token> ORG=<org id> ./setup.sh
#
# Safe to run again: the application is reused and a device that already has a token file
# keeps it (delete the file to get a new credential). Tokens are never printed.
set -euo pipefail

API=${API:-http://localhost:8000/api/v1}
EMAIL=${EMAIL:-owner@example.com}
PASSWORD=${PASSWORD:-dev-password-123}
DEVICES=${DEVICES:-5}
SLUG=heating-sim
HERE=$(cd "$(dirname "$0")" && pwd)
TOKENS="$HERE/tokens"

for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "setup.sh needs $tool" >&2; exit 1; }
done

# call METHOD PATH [JSON]: the response body on 2xx, else the error on stderr and exit.
call() {
  local method=$1 path=$2 body=${3:-} out status
  out=$(mktemp)
  status=$(curl -sS -o "$out" -w '%{http_code}' -X "$method" "$API$path" \
    -H "authorization: Bearer $TOKEN" -H 'content-type: application/json' ${body:+-d "$body"})
  if [[ $status != 2* ]]; then
    echo "$method $path: HTTP $status $(jq -c '.error // .detail // .' "$out" 2>/dev/null || cat "$out")" >&2
    rm -f "$out"
    exit 1
  fi
  cat "$out"
  rm -f "$out"
}

if [[ -z ${TOKEN:-} ]]; then
  TOKEN=$(curl -sS "$API/auth/login" -H 'content-type: application/json' \
    -d "$(jq -n --arg e "$EMAIL" --arg p "$PASSWORD" '{email: $e, password: $p}')" | jq -r '.access_token // empty')
  [[ -n $TOKEN ]] || { echo "Login as $EMAIL failed. Set TOKEN, or EMAIL and PASSWORD." >&2; exit 1; }
fi

ORG=${ORG:-$(call GET /organizations | jq -r '.[0].id // empty')}
[[ -n $ORG ]] || { echo "This user belongs to no organization." >&2; exit 1; }
echo "Organization $ORG"

mapfile -t DEVICE_ROWS < <(call GET "/organizations/$ORG/devices?page_size=100" \
  | jq -r --argjson n "$DEVICES" '[.items[] | select(.is_enabled != false)] | .[:$n][] | "\(.id) \(.name)"')
if (( ${#DEVICE_ROWS[@]} < DEVICES )); then
  echo "Found ${#DEVICE_ROWS[@]} enabled device(s), the simulator wants $DEVICES." >&2
  echo "Add devices first (see README.md, \"Devices\"), or run with DEVICES=${#DEVICE_ROWS[@]}." >&2
  exit 1
fi

APP=$(call GET "/organizations/$ORG/applications" | jq -r --arg s "$SLUG" '.[] | select(.slug == $s) | .id')
if [[ -z $APP ]]; then
  APP=$(call POST "/organizations/$ORG/applications" "$(jq -n --arg s "$SLUG" '{
      slug: $s, name: "Heating simulator",
      permissions: {publish: ["heating.**"], read: ["heating.**"]}}')" | jq -r .id)
  echo "Created application $SLUG ($APP)"
else
  echo "Reusing application $SLUG ($APP)"
fi

mkdir -p "$TOKENS"
chmod 700 "$TOKENS"
for row in "${DEVICE_ROWS[@]}"; do
  id=${row%% *} name=${row#* }
  file="$TOKENS/$id.token"
  if [[ -s $file ]]; then
    echo "  $name: keeping tokens/$id.token"
    continue
  fi
  body=$(jq -n --arg d "$id" --arg n "heating-sim $name" \
    '{name: $n, device_id: $d, environment: "dev", expires_in_days: 7}')
  # The token goes straight to its file: never to the terminal or a variable that is echoed.
  (umask 077; call POST "/organizations/$ORG/applications/$APP/credentials" "$body" | jq -r .token > "$file")
  [[ -s $file ]] || { rm -f "$file"; echo "No token returned for $name" >&2; exit 1; }
  echo "  $name: wrote tokens/$id.token"
done
echo "Done. Start the simulator: python sim.py"
