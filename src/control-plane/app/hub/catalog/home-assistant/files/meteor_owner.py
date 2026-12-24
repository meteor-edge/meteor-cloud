"""MeteorHub: the owner login of Home Assistant, from the install form.

Runs with Home Assistant's own Python before it starts.

- First start: makes what the web page's first step ("create your account")
  makes: the user admin with the form's password, an administrator and the
  owner, and marks the step done, so nobody else can claim the owner account.
  Safe to run again if a first start was cut short.
- Later starts: only when the form's password changed since the last time it
  was set (a bcrypt hash of it is kept in .storage/meteorhub_owner), sets it
  again and signs out every session of admin. A password changed on Home
  Assistant's own page is kept until the form's password changes.
- Web address: the app's address reaches it through a reverse proxy, which Home
  Assistant refuses (400 Bad Request) unless configuration.yaml trusts it. Adds
  that http: block, or the two settings missing from an http: section the file
  already has. Settings the owner wrote there are left as they are.

The other setup steps (location, analytics) are left for the owner on the web page.
"""

import asyncio
import os
import re
import sys
from pathlib import Path

import bcrypt
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.auth.providers.homeassistant import InvalidUser
from homeassistant.config import async_ensure_config_exists
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

CONFIG = "/config"
USERNAME = "admin"
MARKER = Path(CONFIG, ".storage", "meteorhub_owner")

# The proxy that serves the app's web address reaches the device over its tunnel
# (private addresses) and through Docker's published port.
HTTP_BLOCK = """
# Added by MeteorHub: the app's web address reaches Home Assistant through a proxy.
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - 10.0.0.0/8
    - 172.16.0.0/12
    - 192.168.0.0/16
    - 100.64.0.0/10
    - 127.0.0.1
    - ::1
"""


PROXIES = HTTP_BLOCK.split("trusted_proxies:\n", 1)[1].rstrip("\n").splitlines()


def with_proxy_trust(text: str) -> tuple[str, str]:
    """configuration.yaml trusting the web address proxy, and what was done (for the log)."""
    lines = text.splitlines()
    start = next((n for n, line in enumerate(lines) if re.match(r"http:(\s|#|$)", line)), None)
    if start is None:
        return text.rstrip("\n") + "\n" + HTTP_BLOCK, "configuration.yaml trusts the web address proxy"
    if lines[start].split("#", 1)[0].strip() != "http:":
        return text, (
            "http: in configuration.yaml comes from elsewhere, left as it is. For the web address it needs "
            "use_x_forwarded_for: true and trusted_proxies with 10.0.0.0/8 and 172.16.0.0/12"
        )
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][:1] in " \t#"):
        end += 1
    body = lines[start + 1 : end]
    key = re.compile(r"([ \t]+)[a-z_]+\s*:")
    indent = next((match.group(1) for line in body if (match := key.match(line))), "  ")
    keys = {match.group(1) for line in body if (match := re.match(r"[ \t]+([a-z_]+)\s*:", line))}
    added = []
    if "use_x_forwarded_for" not in keys:
        added.append(f"{indent}use_x_forwarded_for: true")
    if "trusted_proxies" not in keys:
        added += [f"{indent}trusted_proxies:"] + [indent + line.strip().replace("- ", "  - ", 1) for line in PROXIES]
    if not added:
        return text, (
            "configuration.yaml sets use_x_forwarded_for and trusted_proxies, left as they are. The web "
            "address needs use_x_forwarded_for: true, and 10.0.0.0/8 and 172.16.0.0/12 trusted"
        )
    note = f"{indent}# Added by MeteorHub: the app's web address reaches Home Assistant through a proxy."
    lines[start + 1 : start + 1] = [note, *added]
    names = " and ".join(key for key in ("use_x_forwarded_for", "trusted_proxies") if key not in keys)
    return "\n".join(lines) + "\n", f"added {names} to the http: section of configuration.yaml"


async def trust_the_proxy(hass: HomeAssistant) -> None:
    await async_ensure_config_exists(hass)  # Home Assistant's default configuration.yaml
    path = Path(CONFIG, "configuration.yaml")
    text = path.read_text(encoding="utf-8")
    changed, done = with_proxy_trust(text)
    if changed != text:
        path.write_text(changed, encoding="utf-8")
    print(f"meteorhub: {done}", flush=True)


def form_password_changed(password: bytes) -> bool:
    if not MARKER.exists():
        return True
    return not bcrypt.checkpw(password, MARKER.read_bytes().strip())


async def set_owner(hass: HomeAssistant, password: str) -> bool:
    onboarding = Store(hass, 4, "onboarding", private=True)
    data = await onboarding.async_load() or {"done": []}
    first_start = "user" not in data["done"]
    dr.async_setup(hass)  # the auth store reads the device registry
    await dr.async_load(hass)
    hass.auth = await auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
    provider = hass.auth.auth_providers[0]
    await provider.async_initialize()
    try:
        await provider.async_change_password(USERNAME, password)
    except InvalidUser:
        if not first_start:
            print("meteorhub: no user admin (renamed?), password left as it is", flush=True)
            return False
        await provider.async_add_auth(USERNAME, password)
    credentials = await provider.async_get_or_create_credentials({"username": USERNAME})
    user = await hass.auth.async_get_user_by_credentials(credentials)
    if user is None:
        user = await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        await hass.auth.async_link_user(user, credentials)
        print(f"meteorhub: owner admin created (owner={user.is_owner})", flush=True)
    else:
        for token in list(user.refresh_tokens.values()):
            hass.auth.async_remove_refresh_token(token)
        print("meteorhub: admin password changed, sessions signed out", flush=True)
    # The auth store saves with a delay: write it now, before onboarding says it is done.
    await hass.auth._store._store.async_save(hass.auth._store._data_to_save())  # noqa: SLF001
    if first_start:
        data["done"].append("user")
        await onboarding.async_save(data)
    return True


async def main(password: str) -> None:
    hass = HomeAssistant(CONFIG)
    try:
        await trust_the_proxy(hass)
        secret = password.encode()
        if form_password_changed(secret) and await set_owner(hass, password):
            MARKER.parent.mkdir(parents=True, exist_ok=True)
            MARKER.write_bytes(bcrypt.hashpw(secret, bcrypt.gensalt()))
            MARKER.chmod(0o600)
    finally:
        await hass.async_stop(force=True)


if __name__ == "__main__":
    secret = os.environ.pop("WEB_PASSWORD", "")
    if not secret:
        sys.exit("meteorhub: WEB_PASSWORD is not set")
    asyncio.run(main(secret))
