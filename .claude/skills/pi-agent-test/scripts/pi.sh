#!/usr/bin/env bash
# Run commands on a test Pi over one shared SSH connection.
#
#   PI_HOST=192.0.2.10 PI_USER=pi PI_PASSWORD=... pi.sh <command> [args]
#
#   pi.sh check              connect and print OK (opens the shared connection)
#   pi.sh run  '<shell>'     run as the login user
#   pi.sh sudo '<shell>'     run as root (uses PI_PASSWORD if sudo asks for one)
#   pi.sh put  <local> <remote>   copy a file to the Pi
#   pi.sh close              close the shared connection
#
# PI_PASSWORD is optional: without it SSH keys are used. The password is only
# read from the environment; it is never written to a file or put in argv.
set -euo pipefail

: "${PI_HOST:?set PI_HOST}"
: "${PI_USER:?set PI_USER}"
here="$(cd "$(dirname "$0")" && pwd)"
sock="${TMPDIR:-/tmp}/pi-agent-test-${PI_USER}@${PI_HOST}"

opts=(-o ControlMaster=auto -o "ControlPath=$sock" -o ControlPersist=15m
	-o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
if [ -n "${PI_PASSWORD:-}" ]; then
	# OpenSSH reads the password from the askpass helper, which prints $PI_PASSWORD.
	export SSH_ASKPASS="$here/askpass.sh" SSH_ASKPASS_REQUIRE=force DISPLAY="${DISPLAY:-none}"
	opts+=(-o PreferredAuthentications=publickey,password,keyboard-interactive)
else
	opts+=(-o BatchMode=yes)
fi
target="$PI_USER@$PI_HOST"

case "${1:-}" in
check) ssh "${opts[@]}" "$target" 'echo OK' ;;
run) ssh "${opts[@]}" "$target" "$2" ;;
sudo)
	cmd="$2"
	if ssh "${opts[@]}" "$target" 'sudo -n true' 2>/dev/null; then
		ssh "${opts[@]}" "$target" "sudo -n sh -c $(printf '%q' "$cmd")"
	else
		: "${PI_PASSWORD:?sudo on this Pi needs a password: set PI_PASSWORD}"
		printf '%s\n' "$PI_PASSWORD" |
			ssh "${opts[@]}" "$target" "sudo -S -p '' sh -c $(printf '%q' "$cmd")"
	fi
	;;
put) scp "${opts[@]}" "$2" "$target:$3" ;;
close) ssh "${opts[@]}" -O exit "$target" 2>/dev/null || true ;;
*)
	sed -n '2,13p' "$0" >&2
	exit 2
	;;
esac
