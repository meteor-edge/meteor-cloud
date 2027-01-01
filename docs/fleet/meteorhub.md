# MeteorHub

MeteorHub is the catalog of ready-made apps that you install on devices: a local MQTT broker, protocol gateways and the bridge that sends their data to MeteorCloud. It ships with the control plane, so a new stack shows every app with no setup. Your own apps are under [Artifacts](artifacts.md); a platform admin can [show them in MeteorHub](#show-an-app-in-meteorhub-platform-admins) too.

The catalog format is in [`app/hub/catalog/README.md`](../../src/control-plane/app/hub/catalog/README.md).

## In the console

**Software → MeteorHub** lists the apps, with a search and categories. Open an app to read what it does and what it needs, then **Install**: tick one or more devices (find them by name) or add every device of a group, and the form says right away which devices cannot run the app and why. Those are left out; the others install one after another, and the result names any device that refused and lets you try only those again. Each step of the install links to its deployment.

An app with its own web page (Node-RED, Home Assistant and others) can get a **web address**, `<app>-<public ID>.<apps domain>`, over the device's secure tunnel ([endpoints](endpoints.md)). **Give it a web address** in the install form is on by default for apps with their own login. Type only the name: each device adds its public ID and the apps domain (a number is added when the name is taken there). The address reaches the app's port on the device through the tunnel, so no port forwarding is needed. The app also answers on that port in the device's own network, with or without an address; its own login is what protects it there, and an app without a login is open to that network. An update keeps the address, and turning it off keeps an existing one until you delete it on the Endpoints page.

When an app has a build per device type (variants), each device gets the build that fits its type's family and board, its architecture and capabilities. The install form names the build.

The apps a device has are on its own page, under **Software** ([software](software.md)). Each MeteorHub app there has:

- **Update** when the catalog has a newer version. It keeps the app's settings (also the defaults it was installed with) and passwords. When the new version needs a setting it did not have, use **Settings** instead.
- **Settings**, the install form filled in with the current values. A password left empty keeps the one on the device.
- **Uninstall** (owners and admins), optionally with its data. The broker and the bridge go too when no other hub app on the device needs them; deleting data then also deletes theirs, with any data not sent to MeteorCloud yet. A volume that another container on the device still uses is kept.
- **Open** when it has a web address.
- **Roll back** (owners, admins, developers) when an earlier version (or earlier settings) worked on that device. It installs that version again with the settings and passwords it had then; only the app goes back, not the broker or the bridge. The app's data stays, so an app that changed its data for the newer version may not read it any more. The web address stays as it is: if the newer version answers on another port, set the port back on the Endpoints page.
- Its state, and a link to its deployment.

Every hub app is watched after an install or update ([automatic rollback](rollback.md)). When the new version does not come up in time, the device goes back to the version it ran before on its own. The device's page then shows the version it runs, the device's reason, and **Roll back**, which makes the earlier version the one the device should run. An app whose `app.toml` has no `health_check` gets one: up within 3 minutes, then healthy for 30 seconds.

## Apps with a USB stick

**Zigbee2MQTT** and **Z-Wave JS UI** use a USB stick on the device. The install form asks for its path; use `/dev/serial/by-id/…` (run `ls /dev/serial/by-id` on the device) so it stays the same after a restart. The device type must allow that path in its **Host access** settings under Devices, for example `/dev/serial/by-id/*` ([device types](device-types.md)). Otherwise the install is refused with `422 hub_host_access` before anything is deployed.

Zigbee2MQTT can also open MQTT to the device's network without a login, on ports 1883 and 9001 (WebSocket): choose **Open, without a login** at **MQTT on the local network** in the install form or in Settings. It is closed by default, because anyone who can reach the device, and any web page opened on that network, can then read the Zigbee devices and send them any command. Pairing and Zigbee2MQTT's settings stay behind the web page's password. After you close it, look at the app's state: **Rolled back** means that the device went back to the earlier settings, with the ports open.

Each Zigbee device becomes the thing `zigbee:<IEEE address>` and each Z-Wave node `zwave:<node id>`, with a stream per thing under App data. Pair or include devices on the app's own web page (give it a web address), with the password from the install form. A Zigbee group has no address and is named after the group. Node ids belong to one Z-Wave network: a stick with another network continues the streams of the old one's nodes.

## LoRaWAN (ChirpStack)

**ChirpStack** runs a LoRaWAN network server on the device, with its database (PostgreSQL) and cache (Valkey). Point your gateways' packet forwarders (Semtech UDP) at the device's port **1700/udp**, pick the region in the install form, and add gateways and sensors on ChirpStack's web page (user `admin`, the password from the form). Each sensor becomes the thing `lorawan:<DevEUI>`; its values are what the device profile's decoder returns.

## Node-RED

**Node-RED** gets a login for the user `admin` with the password from the install form, and its own login on the local broker: in an MQTT node use server `mosquitto`, user `${LOCAL_MQTT_USER}` and password `${LOCAL_MQTT_PASSWORD}`. Flows can read every app's topics and write under `nodered/`. The flows' HTTP and WebSocket endpoints ask for the `admin` login too.

## Home Assistant and Uptime Kuma

Both normally let their first visitor create the owner account. MeteorHub makes that account, `admin`, from the install form before the web page opens, so nobody on the device's network can claim it. Changing the password in the app's settings changes it in the app and signs out its sessions; a password changed on the app's own page is kept until you change the one in MeteorHub. Passwords are limited to 72 bytes (bcrypt), so accents and emoji count for more than one character.

Home Assistant refuses requests that come through a proxy (400 Bad Request) unless its web settings trust it, and the web address always comes through one. Since 2026.12 Home Assistant keeps those settings in `.storage/http` and reads an `http:` block in `configuration.yaml` only once, as a trial it drops unless someone confirms it on its page within 5 minutes. So at each start MeteorHub adds `use_x_forwarded_for: true` and `trusted_proxies` (private ranges) to the confirmed web settings when they are missing, and takes out the `http:` block its earlier versions added to `configuration.yaml`. Settings you set yourself are kept. The app log says what it did (`meteorhub: ...`). If you set your own `trusted_proxies`, include `10.0.0.0/8` and `172.16.0.0/12`. An install that still answers 400 is fixed by **Update** to 2026.12.3-3.

- **Home Assistant**: sign in, then finish its own setup (location, units). MeteorHub makes its web settings trust the web address proxy. It runs on the device's own network, so it finds the devices in the home by itself (mDNS, UPnP), and it finds what is paired in Zigbee2MQTT on the same device through the local broker. The device type must allow the **device's network** in its **Host access** settings under Devices ([device types](device-types.md#host-access)); otherwise the install form says so and the install or update is refused. Port 8123 of the device must be free.
- **Uptime Kuma**: uses its own SQLite database. A password change signs everyone out.

## Telegraf and InfluxDB 3 Core

- **Telegraf** reads an OPC UA server (nodes listed in the install form) and, if you like, the device's CPU, memory and load. Values arrive on `things.opcua.<machine name>` and `things.system.device`. It has no web page.
- **InfluxDB 3 Core** keeps history on the device. Its admin token comes from the install form (`apiv3_` and 20 to 100 letters, digits, `-` or `_`); changing it there makes the new one work and deletes the old one. Its API (port 8181) can get a web address, off by default.
- To keep a copy of Telegraf's values on the device, install InfluxDB 3 Core first, then choose **Keep a copy on the device** in Telegraf's form with the same token. Other apps on the device reach it as `http://influxdb:8181`.

## Frigate (cameras)

**Frigate** records one IP camera and detects people, cars and animals on the device's CPU. The camera's RTSP address, with its login, is a secret from the install form. Its admin login `admin` gets the form's password within a minute of the first start (Frigate starts with a random one). Only the login-protected page (port 8971) is published. Builds for Coral, Jetson, NVIDIA and Rockchip accelerators are not offered yet: they need the agent to report the device's accelerators and to start containers with them.

## What an install does

1. Checks the device: its architecture, Docker Compose, and an agent new enough for the local network (`local_bus`) and secrets. Update meteorcli when it is too old.
2. Installs the apps it needs first. An app that sends data needs the local broker (`mosquitto`) and the bridge (`meteor-bridge`). A device that already runs the same version keeps them as they are.
3. Fills in the app's form, renders a Compose stack and deploys it like any other stack. Form passwords and the local broker logins are Deploy secrets: they are not in the stored stack. On the device, the agent writes them to `.env.meteorcloud` in the app's directory, which only the agent's user and root can read.

The first install in an organization also:

- makes one login per app on the local broker, with a random password sealed in the database (the same on every device);
- makes the application `meteorhub-bridge`, which may publish `things.**` and `bridge.status`. The bridge sends its data as this application.

An app runs once per device: its stack is always the Compose project `hub-<app>`, so installing again replaces it and never starts a second copy. While an install of an app on a device is still running, another install, update or settings change of that app on that device is refused (`409 hub_install_in_progress`), also when two arrive at once; wait for it to finish, or cancel its deployment. The same app with the same settings is the same stack. Installing an app again deploys it again (a repair, or new passwords); the broker and the bridge are deployed again only when they are broken or another version. If an app's Deploy is refused (a port taken), the broker and bridge ordered before it stay.

Installed apps show where an install is: **Queued** (a device installs one app at a time), **Downloading and starting**, **Starting** (the device waits for the app to answer), then **Running**. The first install of a large app, such as Home Assistant, takes several minutes, almost all of it the image download. **Waiting for the device** means the device is offline.

## API

All under `/api/v1/organizations/{org}/hub`:

| Call | What |
| --- | --- |
| `GET /apps` | The catalog. Apps with `hidden: true` come with other apps |
| `GET /apps/{slug}` | One app with its README, license and install form |
| `POST /apps/{slug}/preview` `{"device_ids": [...]}` | Which devices can run it, and why not |
| `POST /apps/{slug}/install` `{"device_id": "...", "values": {...}, "web": true, "web_name": "home"}` | Install on one device (the console calls it once per device). The answer lists a step per app. `web`, `web_name` (the name part only) and `web_hostname` (the whole address) are optional; give at most one of the last two |
| `GET /installed?device_id=` | Hub apps on devices, with the newest catalog version, the build (`variant`), the web address (`url`) and whether its certificate is there (`certificate_status`) |
| `GET /devices/{device}/apps/{slug}` | One installed app: its settings (no passwords) and which passwords are set |
| `POST /devices/{device}/apps/{slug}/update` | Install the newest version with the same settings. `422 hub_settings_needed` when it needs a new setting |
| `POST /devices/{device}/apps/{slug}/rollback` | Install the earlier version that worked on the device again, with its settings and passwords. `422 hub_no_previous_version` after a first install. Send the `deployment_id` that `GET /installed` showed: `409 hub_app_changed` when the app got another deployment since. `GET /installed` gives `previous_version`, and `running_version` plus `last_error` when the device went back on its own |
| `POST /devices/{device}/apps/{slug}/uninstall` `{"delete_data": false}` | Remove the app, then the broker and bridge if nothing else needs them. `delete_data` deletes the data of all that go, also what the bridge has not sent yet. Needs a meteorcli that can uninstall |

Reading needs `hub.read`. Installing and updating need `hub.install` and `deployment.create` (rolling back also `deployment.rollback`), and a web address `endpoint.create`; uninstalling needs `deployment.uninstall` ([permissions](../authorization/rbac.md)). The audit log has `hub.install`, `hub.update`, `hub.rollback` and `hub.uninstall`.

## New app versions

Every catalog image is pinned by digest, so installs and rollbacks are exact. The workflow **MeteorHub updates** (`.github/workflows/hub-update.yml`, Mondays and on demand) looks for newer upstream releases and opens one PR per app, such as `hub: ThingsBoard IoT Gateway 3.8.6 -> 3.8.7`. A new major version is only taken for apps with `track = "major"`, and its PR is labelled `needs-review`. After the merge, the next control-plane image has the new version, and installed apps show it with **Update**. Nothing changes on a device until someone updates it. For an app that runs an image built with MeteorCloud (the gateway), devices get the new version after the next `make up`, or once a MeteorCloud release has it and `HUB_PLATFORM_IMAGE_TAG` is set to that release.

To set it up, turn on **Settings → Actions → Allow GitHub Actions to create and approve pull requests**. PRs opened with the default token do not start CI, so add the secret `HUB_UPDATE_TOKEN` (a token with contents and pull requests write) to have the checks run by themselves.

## Show an app in MeteorHub (platform admins)

Every app in MeteorHub is an [artifact](artifacts.md). [Platform admins](../authorization/rbac.md#platform-admins-whole-installation) decide which ones it shows, for every organization of the installation.

The apps that come with MeteorCloud are artifacts of the organization **meteor-edge**, which MeteorCloud makes when the first platform admin exists; that person owns it. An organization that is already called meteor-edge is used only when a platform admin owns it; otherwise the new one gets the address `meteor-edge-2`. It cannot be deleted. Invite others to it to prepare apps there; only platform admins can show them.

To show an app:

1. Make it like any other app ([Artifacts](artifacts.md)), and give it a README, a summary and labels for its settings on its page. A setting of type password is asked for at install and is never in the app.
2. On the app's page, tick **Show in MeteorHub**. The page lists what is missing first and asks once for a category and the license. For an app with a web page, say if it asks for a login (without one, the page gets no web address by default). The box is ticked only while MeteorHub shows this version.

MeteorCloud then checks the app like its own: every image must be public or in your own [registry](../registry.md), and is pinned to its exact version. CPUs come from the images. Device types must be built-in ones, because every organization has its own; the app then installs only on those.

- **An app of another organization** you are a member of is copied into meteor-edge, with its images from your registry (to `hub/<app>/`). The original stays private, and the copy changes only when you show another version.
- **New version:** the save form asks, already ticked, if MeteorHub shows the new version instead. It must be a higher version. In MeteorHub, `1.4` is `1.4-1`. Devices keep what they run and get **Update**. A corrected README, summary or icon shows at once; changed labels of settings show after **Save** on the MeteorHub card. For an app copied from another organization, a change of its settings that changes the containers, such as a new setting, needs a new version (`409 hub_app_changed`).
- **An app that comes with MeteorCloud** changes the same way, for example `2026.12.3-4-1` after `2026.12.3-4`. Your version stays in use until a MeteorCloud upgrade brings the same or a newer one. To go back at once, tick the version that came with MeteorCloud. Its own version stays as it came, except for README, summary and icon. Parts the form has no fields for (a USB stick, builds per device type, the login on the local broker, templates) are listed under **Advanced** and stay in new versions.
- **Settings** are filled into the variables of a container. MeteorHub names them in lower case (`WHOAMI_NAME` is `whoami_name`), which matters only for the API. An app that uses one elsewhere (in a command or a port) is refused, with the place named; a password may be used there, because the device fills it in. Also refused: a setting without a default on the page that is used with different fallbacks, or with and without one (`${HOST:-db}` and `${HOST}`), and `${HOST:+text}`.
- **Untick it:** the app leaves MeteorHub at once, so no new installs. On the page of another version, use **Remove … from MeteorHub**. Devices that have the app keep it, and its settings, updates and rollback still work.
- The local broker and the bridge are always there, because other apps need them.

A version that MeteorHub shows cannot be deleted, nor the newest one that came with MeteorCloud, and only platform admins change its README, summary and icon. Hub apps of meteor-edge with such special parts are installed from MeteorHub, not with a Deploy (`422 install_from_hub`). Changes are audited (`hub_app.publish`, `hub_app.unlist`).

| API: `/api/v1/platform/hub/artifacts/{artifact_id}` | |
| --- | --- |
| `GET` | If MeteorHub shows this version, and what is missing |
| `PUT` `{"category", "license", "license_text", "homepage", "web_login"}` | Show it, or change these. `422 hub_app_invalid` lists every problem |
| `DELETE` | Take the app out of MeteorHub, from any of its versions |

## Testing without hardware

`make hub-e2e` (CI job `hub-e2e`) installs apps through the API and runs the stacks the device gets on Docker, next to a stand-in data API: the ThingsBoard gateway with a simulated Modbus device, ChirpStack with a simulated LoRaWAN gateway and sensor, and Telegraf with a simulated OPC UA PLC. It passes when their values arrive on `things.modbus.<machine>`, `things.lorawan.<DevEUI>` and `things.opcua.<machine>` ([details](../../tests/hub-e2e/README.md)).

## Images built with MeteorCloud

The bridge (which Zigbee2MQTT, Z-Wave JS UI, ChirpStack, Telegraf and the ThingsBoard gateway need) and our ThingsBoard gateway image come from the MeteorCloud source, not from the catalog. Where devices get them:

- **`make up`, Ansible (images built on the server):** the installer builds both for arm64, amd64 and arm/v7 and pushes them to your own [registry](../registry.md) as `hub/meteor-bridge` and `hub/hub-tb-gateway`. Nothing to set. It needs the registry, which is on by default with a domain and HTTPS. When a build fails, the install goes on and says so; run it again. An unchanged image is not built again. Off: `hub_images_build: false`.
- **Release images, Helm, a mirror:** set `HUB_PLATFORM_IMAGE_TAG` (Ansible: `hub_platform_image_tag`) to the release your devices pull, and `HUB_PLATFORM_IMAGE_PREFIX` when you mirror them ([variables](../development.md)). This wins over the images built on the server.

Without either, apps that use these images cannot be installed, and the install form says so. Devices need a `meteorcli` that can pull a stack's images from the registry.
