"""MeteorHub: the admin login of Frigate, from the install form.

Started in the background by start.sh, next to Frigate. Once Frigate's internal API
answers (port 5000 inside the container, treated as admin by Frigate and never
published), sets the password of admin, which signs out its sessions. Only when the
form's password changed since the last time (a PBKDF2 hash of it is kept in
/config/.meteorhub-owner): a password changed on Frigate's own page is kept until
the form's changes. Touches /tmp/meteorhub-ready, which the health check needs, once
the password is the form's. Standard library only.
"""

import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:5000/api"
MARKER = "/config/.meteorhub-owner"
READY = "/tmp/meteorhub-ready"
ROUNDS = 600_000


def digest(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), ROUNDS).hex()


def unchanged(password: str) -> bool:
    try:
        with open(MARKER, encoding="ascii") as f:
            salt, kept = f.read().strip().split("$", 1)
    except (OSError, ValueError):
        return False
    return hmac.compare_digest(digest(password, salt), kept)


def wait_for_frigate() -> None:
    while True:
        try:
            with urllib.request.urlopen(f"{API}/version", timeout=5):
                return
        except (urllib.error.URLError, OSError):
            time.sleep(3)


def set_password(password: str) -> int:
    request = urllib.request.Request(
        f"{API}/users/admin/password",
        data=json.dumps({"password": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as err:
        return err.code
    except (urllib.error.URLError, OSError):
        return 0  # Frigate restarting


def ready() -> None:
    open(READY, "w").close()


def main() -> None:
    password = os.environ.pop("WEB_PASSWORD", "")
    if not password:
        sys.exit("meteorhub: WEB_PASSWORD is not set")
    if unchanged(password):
        ready()
        return
    wait_for_frigate()
    tries = 0
    # Until it works: the app stays unhealthy (and an install rolls back) meanwhile.
    while True:
        status = set_password(password)
        if status == 200:
            salt = secrets.token_hex(16)
            fd = os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(f"{salt}${digest(password, salt)}\n")
            print("meteorhub: admin password set", flush=True)
            ready()
            return
        if status == 404:
            print("meteorhub: no user admin (deleted?), password left as it is", flush=True)
            ready()
            return
        tries += 1
        if tries % 12 == 0:
            # Constant words only: the status comes from a request that carries the password.
            reason = "unexpected answer"
            if status == 0:
                reason = "Frigate not answering"
            elif status == 429:
                reason = "rate limited"
            print(f"meteorhub: still setting the admin password ({reason})", file=sys.stderr, flush=True)
        time.sleep(5)  # 429 (rate limit) or Frigate (re)starting


if __name__ == "__main__":
    main()
