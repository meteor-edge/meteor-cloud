# MeteorHub catalog

Each folder is one app that users install from MeteorHub. The control plane loads and checks all of them at start (`app/hub/catalog.py`), so a fresh stack shows every app with no seed step (they are also added as artifacts to the organization meteor-edge, `app/hub/home.py`), and a broken app fails CI and start-up instead of an install.

```
<slug>/
  app.toml      manifest (below)
  icon.svg      under 50 KB, no scripts
  README.md     what it does, what you need, what is tested
  LICENSE.md    upstream license
  files/        config files; `template = true` ones are filled in from the install form
  test/sample-config.json   form values the tests render (optional)
```

## Manifest essentials

- `version = "<upstream>-<packaging revision>"`, `maturity = "beta"` until it runs on real hardware.
- `[stack]` is a stack builder stack (`StackService` fields) plus:
  - `local_bus = true`: the services may join the device's internal network `meteor-local`, where the local Mosquitto is `mosquitto:1883`.
  - `meteorcloud = true`: the stack gets an app token (the bridge).
  - `health_check = { timeout_seconds, stable_seconds, rollback }`: how long the app has to come up after an install or update before the device goes back to the version before ([automatic rollback](../../../../../docs/fleet/rollback.md)). Default: 180 s, then 30 s healthy. Give slow starters more.
  - `platform_image = true` on a service: an image built with MeteorCloud (`meteor-bridge`, `hub-tb-gateway`); its tag comes from the platform.
  - `secret_env`: environment variables filled in from Deploy secrets (passwords). MeteorHub never writes them into the stack or its files; an app that reads its settings only from its own store (Z-Wave JS UI, Home Assistant) keeps its broker login there, in its volume.
  - `host_devices = [{ field, target }]` on a service: a USB stick whose path the user types in a form field (a `string` with a `^/dev/` pattern), mapped to `target` in the container. The device type's host access must allow the path.
  - `network_mode = "host"` on a service: the device's own network, only for apps that find devices by broadcast. The device type's host access must allow it. Such a service reaches the local broker at `127.0.0.1:11883`.
  - `show_if = { field = "value" }` on a service: it is in the stack, with its ports, only when that select field has that value.
  - `[[stack.bundle]]`: files next to `compose.yaml`; `show_if` picks files by a select field.
- `[[form]]`: install form fields (`string`, `integer`, `number`, `boolean`, `select`, `password`, `table`). `${field}` in a template or a service environment value is replaced with the value, encoded for the file type (JSON for `.json`/`.yaml`, TOML with inline tables for `.toml`). A `table` column of type string may have a `pattern` (then it must be filled) and `unique = true`. A password field of at most 72 characters is limited in UTF-8 bytes too (bcrypt reads 72). `${hub_*}` are platform values. Upper-case `${NAME}` is left for Compose. In a service environment value `$$` is a plain `$`, as in Compose. A password field `foo` must be a service's `secret_env` `FOO`.
- `local_bus = { user, password_env, acl }`: the app's own login on the local broker and its topics (Mosquitto ACL lines). The password is generated per organization.
- `data = { profile }`: the bridge profile that turns the app's topics into `meteor.thing/v1` messages; such an app requires `meteor-bridge`.
- `web = { service, port, label, login }`: the app's own web page. `port` must be a device port the service publishes (`ports = ["1880:1880"]`); a service with `network_mode = "host"` opens it on the device itself. `login = "none"` needs `default_off = true`, since anyone with the address can open the page.
- `[[variants]]`: per device type builds; first match wins, the last one (no `match`) is the default. `match` takes `families`, `boards`, `architectures` and `capabilities`; a variant can swap one service's `image = { service, tag, digest }` and add `environment`.
- `upstream = { registry, repository, tag_pattern, track, notes }`: where newer releases come from. `track` is `patch`, `minor` (same major, the default) or `major`. An image built with MeteorCloud (`platform_image`) is updated through the `FROM` line of its Dockerfile in `src/device-plane/hub-images/`.

## Checks

- `python -m pytest -q tests/test_hub_catalog.py` (control plane): every app loads, renders its sample config, and the rules hold (digests, no privileged containers, Redis 7.2, passwords never in files, ACL users unique).
- `python3 scripts/hub/check-images.py`: every pinned digest exists in its registry and has the architectures the app lists (CI job "MeteorHub catalog images").
- `python3 scripts/hub/update-catalog.py [--write] [app ...]`: newer upstream releases within `track`; `--write` pins the tag, digest and `version = "<new>-1"`. The workflow `hub-update.yml` runs it weekly and opens one PR per app.
