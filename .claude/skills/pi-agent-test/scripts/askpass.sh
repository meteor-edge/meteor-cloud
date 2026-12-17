#!/bin/sh
# SSH_ASKPASS helper for pi.sh: hands OpenSSH the password from the environment.
printf '%s\n' "$PI_PASSWORD"
