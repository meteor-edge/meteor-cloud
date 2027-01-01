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
  Assistant refuses (400 Bad Request) unless its web settings trust it. Since
  2026.12 those live in .storage/http, not configuration.yaml: the YAML is read
  once, as a trial that is dropped unless someone confirms it on the web page
  within 5 minutes. So the two missing settings are added to the confirmed
  (stable) web settings with Home Assistant's own store. Settings the owner
  set are left as they are. The http: block earlier versions added to
  configuration.yaml is taken out again.
- Zigbee: adds the MQTT integration once, connected to the device's local
  broker, where Zigbee2MQTT from MeteorHub announces its devices. Not when the
  owner already has an MQTT integration, or removed this one.

The other setup steps (location, analytics) are left for the owner on the web page.
"""

import asyncio
import os
import sys
from pathlib import Path

import bcrypt
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.auth.providers.homeassistant import InvalidUser
from homeassistant.components.http import config as http_config
from homeassistant.config_entries import ConfigEntryStore
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

CONFIG = "/config"
USERNAME = "admin"
# The local broker's port on the device itself (mosquitto/app.toml), and this app's login on it.
BROKER = {"broker": "127.0.0.1", "port": 11883, "username": "hass"}
MQTT_ENTRY_ID = "meteorhublocalbroker"
MQTT_MARKER = Path(CONFIG, ".storage", "meteorhub_mqtt")
MARKER = Path(CONFIG, ".storage", "meteorhub_owner")

# The proxy that serves the app's web address reaches the device over its tunnel
# (private addresses) and through Docker's published port.
PROXIES = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.1/32", "::1/128"]

# What MeteorHub up to 2026.12.3-2 added to configuration.yaml. Home Assistant
# now ignores it there, and warns while it is present.
OLD_HTTP_BLOCK = """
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


def with_proxy_trust(settings: dict) -> tuple[dict, str]:
    """Home Assistant's web settings trusting the web address proxy, and what was done (for the log)."""
    settings = dict(settings)
    added = []
    if "use_x_forwarded_for" not in settings:
        settings["use_x_forwarded_for"] = True
        added.append("use_x_forwarded_for")
    if "trusted_proxies" not in settings:
        settings["trusted_proxies"] = list(PROXIES)
        added.append("trusted_proxies")
    if not added:
        return settings, (
            "web settings set use_x_forwarded_for and trusted_proxies, left as they are. The web address "
            "needs use_x_forwarded_for on, and 10.0.0.0/8 and 172.16.0.0/12 trusted"
        )
    return settings, f"added {' and '.join(added)} to the web settings"


def without_old_block(text: str) -> str:
    """configuration.yaml without the old block, only when nothing was added under it."""
    at = text.find(OLD_HTTP_BLOCK)
    if at < 0:
        return text
    rest = text[at + len(OLD_HTTP_BLOCK) :]
    # A comment does not end the block: what follows it can still belong to http:.
    # An indented one is kept with the block: without it, a text above could take it in.
    lines = (line for line in rest.splitlines() if line.strip() and not line.startswith("#"))
    if next(lines, "")[:1] in (" ", "\t"):
        return text  # the owner added lines to it: leave the file as it is
    return text[:at] + "\n" + rest


def replace_file(path: Path, data: bytes, mode: int) -> None:
    """All or nothing: a stop in the middle (power cut) leaves the file as it was."""
    path = path.resolve()  # a link stays one
    new = path.with_name(path.name + ".meteorhub-new")
    with new.open("wb") as file:
        new.chmod(mode)
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    new.replace(path)


def _without_meta(settings: dict) -> dict:
    return {key: value for key, value in settings.items() if key not in ("created_at", "error", "error_message")}


async def trust_the_proxy(hass: HomeAssistant) -> None:
    yaml = Path(CONFIG, "configuration.yaml")
    if yaml.exists():
        text = yaml.read_text(encoding="utf-8")
        if (cleaned := without_old_block(text)) != text:
            replace_file(yaml, cleaned.encode(), yaml.stat().st_mode & 0o777)
            print("meteorhub: took the old http: block out of configuration.yaml", flush=True)
    store = await http_config.async_get_and_load_store(hass)
    stable, done = with_proxy_trust(store.stable)
    pending = store.pending
    if pending is not None and pending.get("error") is None:
        # Settings changed on the web page and still on trial: the trial must stay reachable too.
        pending, _ = with_proxy_trust(pending)
        if _without_meta(pending) == _without_meta(stable):
            pending = None  # nothing left to try; a trial would restart Home Assistant after 5 minutes
    if stable != store.stable or pending != store.pending:
        # The confirmed settings, as the web page's confirm step sets them.
        store._stable = stable  # noqa: SLF001
        store._pending = pending  # noqa: SLF001
        await store._async_persist()  # noqa: SLF001
    print(f"meteorhub: {done}", flush=True)


def with_local_broker(entries: list[dict], password: str, added_before: bool, now: str) -> tuple[list[dict], str]:
    """Home Assistant's integrations with MQTT on the device's local broker, and what was done (for the log)."""
    data = {**BROKER, "password": password}
    ours = next((entry for entry in entries if entry["entry_id"] == MQTT_ENTRY_ID), None)
    if ours is not None:
        if {name: ours["data"].get(name) for name in BROKER} != BROKER:
            return entries, "the MQTT integration was changed by the owner, left as it is"
        updated = {**ours, "data": {**ours["data"], **data}}
        return [updated if entry is ours else entry for entry in entries], "MQTT uses the local broker"
    if added_before or any(entry["domain"] == "mqtt" for entry in entries):
        return entries, "MQTT is the owner's to set up, left as it is"
    entry = {
        "created_at": now,
        "data": data,
        "disabled_by": None,
        "discovery_keys": {},
        "domain": "mqtt",
        "entry_id": MQTT_ENTRY_ID,
        "minor_version": 1,
        "modified_at": now,
        "options": {},
        "pref_disable_new_entities": None,
        "pref_disable_polling": None,
        "source": "user",
        "subentries": [],
        "title": "MeteorHub local broker",
        "unique_id": None,
        "version": 2,
    }
    return [*entries, entry], "added MQTT on the local broker"


async def use_local_broker(hass: HomeAssistant, password: str) -> None:
    store = ConfigEntryStore(hass)
    stored = await store.async_load() or {"entries": []}
    entries, done = with_local_broker(
        stored["entries"], password, MQTT_MARKER.exists(), dt_util.utcnow().isoformat()
    )
    if entries != stored["entries"]:
        await store.async_save({**stored, "entries": entries})
    if any(entry["entry_id"] == MQTT_ENTRY_ID for entry in entries):
        # Also when the entry was there before: a start cut short right after saving it left no marker.
        MQTT_MARKER.touch(mode=0o600)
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


async def main(password: str, broker_password: str) -> None:
    hass = HomeAssistant(CONFIG)
    try:
        try:
            await trust_the_proxy(hass)
        except Exception as error:  # noqa: BLE001 - Home Assistant must start anyway, only its web address fails
            print(f"meteorhub: could not set the web address proxy in the web settings: {error!r}", flush=True)
        try:
            if broker_password:
                await use_local_broker(hass, broker_password)
        except Exception as error:  # noqa: BLE001 - only the Zigbee devices are missing then
            print(f"meteorhub: could not set up MQTT on the local broker: {error!r}", flush=True)
        secret = password.encode()
        if form_password_changed(secret) and await set_owner(hass, password):
            MARKER.parent.mkdir(parents=True, exist_ok=True)
            replace_file(MARKER, bcrypt.hashpw(secret, bcrypt.gensalt()), 0o600)
    finally:
        await hass.async_stop(force=True)


if __name__ == "__main__":
    secret = os.environ.pop("WEB_PASSWORD", "")
    if not secret:
        sys.exit("meteorhub: WEB_PASSWORD is not set")
    asyncio.run(main(secret, os.environ.pop("LOCAL_MQTT_PASSWORD", "")))
