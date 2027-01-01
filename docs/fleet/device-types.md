# Device types and groups

Device types and device groups are organization-scoped catalogs used to classify
and organize devices. They are optional: a device can register without either.

## Device types

A **device type** is a hardware model (e.g. "Raspberry Pi 4", "Jetson Orin").
Each type has:

- `name` — unique within the organization (case-insensitive)
- `slug` — unique within the organization; derived from the name when omitted
- `description`, `manufacturer`, `model`, `architecture` — optional text
- `family` — the board family: `raspberry-pi`, `jetson`, `beagleboard`, `x86` or `other`
  (`GET /device-type-families` lists them with labels). It picks the icon and groups the Device
  Types page. Optional; a type without one is listed under Other.
- `badge` — up to 6 characters shown on the icon (`5`, `CM4`, `AGX O`); optional
- `capabilities` and `metadata` — optional JSON objects

Responses also include `device_count` and `artifact_count`.

### Built-in device types

Every organization starts with the known boards, so nobody types them in before enrolling a
device: Raspberry Pi 3, 4, 5, 400, 500, Zero 2 W, Compute Module 4 and 5; NVIDIA Jetson Nano,
Xavier NX, AGX Xavier, Orin Nano, Orin NX, AGX Orin and AGX Thor; BeagleBone Black, BeagleBone
AI-64, BeaglePlay and BeagleY-AI; a generic x86-64 PC and the ASUS NUC 16 Pro. The list is
`app/devices/catalog.py`.

- They are ordinary device types: edit or delete them like any other. A deleted one does not
  come back.
- `metadata.builtin` names the catalog entry. `metadata.support` is `tested` (Raspberry Pi 4
  and 5) or `untested`. `metadata.match_models` lists extra board models to match (for boards that
  report something other than their name).
- A built-in type is skipped in an organization that already has one with the same slug, name
  or board model, so the type suggestion on enrollment never ties. That existing type gets the
  family and badge when it has none.
- None allows host access (`capabilities.stack`); open it per type as below.
- New organizations get them on creation. `python -m app.cli sync-device-types` gives existing
  organizations the entries they never had; it runs after migrations (`make migrate`, Compose,
  Helm), so adding a board to the catalog needs no migration.

### Host access

`capabilities.stack` says what [stacks](artifacts.md#stacks) and single containers
([settings of a container](../registry.md#settings-of-a-container): any `docker` Deploy with `devices`, `binds` or
`privileged`) may use of a device of this type. Nothing is allowed until it is set (on the device
type's **Overview** tab, **Host access**):

```json
{"stack": {"devices": ["/dev/video0", "/dev/ttyUSB*"], "host_paths": ["/opt/models"], "host_network": false, "privileged": false}}
```

- `devices`: exact paths, or a family ending in `*`.
- `host_paths`: directories a stack may mount, with everything under them (`/opt/models` allows
  `/opt/models/yolo`, not `/opt/models2`).
- `host_network`: services may use `network_mode: host` (stacks only). `privileged`: privileged containers.

Only owners and admins set it (permission `device_type.host_access`): a developer can edit a
device type, but a create or change that would alter `capabilities.stack` gets `403`. Host
paths must be written out; `${...}` in a stack's binds is refused, because Compose would fill it
in on the device after this check.

Saving a stack that uses any of these needs device types, and every chosen type must allow it
(`422 host_access_not_allowed`). A Deploy skips devices whose type does not allow it (no type
counts as nothing allowed), and is refused when that leaves no device. Other keys of
`capabilities` stay free-form; `stack` is validated when a device type is created or changed. A device type owns
its [artifacts](artifacts.md) (OS images, containers, …).

### API

All routes require an authenticated user who is a member of the organization.
Creating, updating, and deleting require the **owner** or **admin** role;
members and viewers have read-only access.

| Method | Path |
|--------|------|
| `GET` | `/api/v1/organizations/{org}/device-type-families` |
| `GET` | `/api/v1/organizations/{org}/device-types` |
| `POST` | `/api/v1/organizations/{org}/device-types` |
| `GET` | `/api/v1/organizations/{org}/device-types/{id}` |
| `PATCH` | `/api/v1/organizations/{org}/device-types/{id}` |
| `DELETE` | `/api/v1/organizations/{org}/device-types/{id}` |

A device type that is still assigned to one or more devices cannot be deleted
(`device_type_in_use`); reassign or remove those devices first. A device type
that still has artifacts cannot be deleted either (`device_type_has_artifacts`).
An explicit slug that is already taken returns `device_type_slug_exists`.

## Device groups

A **device group** is a logical grouping (e.g. "Berlin", "Lab"), not hardware.
A device belongs to at most one group; groups are flat (no nesting). A group has
`name`, `slug`, `description`, `labels`, `metadata`, and a computed
`device_count`. The routes mirror device types under `/device-groups`. A group
that is still in use cannot be deleted (`device_group_in_use`).

### Apps of a group

A group has a list of apps: what its devices should have, each in one version with the settings of a
Deploy. **The list installs nothing.** A device that joins the group later shows the apps it does not
have, and a person installs them.

- A [Deploy](deployments.md) to the group puts its app on the list, or moves it to the new version
  (`save_to_groups: false` leaves the list alone). Cancelling or rolling back that Deploy puts the
  earlier version back (one that was not called off itself); uninstalling it takes the app off. OS updates
  are never on the list.
- **Groups → a group → Apps** shows the list. **Install on … missing** shows the devices without the app
  and installs it on them after you confirm. On a device, the apps it misses are in its
  [Software](software.md#apps-on-a-device) tab.
- An app that the devices already have can be added by hand, and any app removed. Removing it
  uninstalls nothing.
- A device that leaves the group keeps its apps.
- The list starts empty after an update to this version: Deploys made before are not added by themselves.

| Method | Path | What |
| --- | --- | --- |
| `GET` | `/device-groups/{id}/apps` | The list (`saved`, with how many devices miss the app), then other apps on the group's devices. Each with how many devices have it, and how many are on another version, installing, stopped, healthy or have a problem |
| `POST` | `/device-groups/{id}/apps` | Add the app of a Deploy that a device of the group got: `{"deployment_id": "…"}` |
| `DELETE` | `/device-groups/{id}/apps/{workload_key}` | Take it off the list |
| `GET` | `/device-groups/{id}/apps/{workload_key}/missing` | The devices without it, and why one cannot get it |
| `POST` | `/device-groups/{id}/apps/{workload_key}/install` | Deploy the group's version and settings to `device_ids` of the group. One Deploy for each build when device types need different ones. Public addresses are not copied. MeteorHub apps are installed from MeteorHub |
| `GET` | `/devices/{id}/group-apps` | The group's apps for one device: `installed`, `other_version`, `missing`, `failed` (the install was tried) or `queued` (a phased Deploy brings it) |

Reading needs `device.read`, changing and installing `deployment.create`, both for that group.

## Assigning devices

Devices are assigned a type/group in three ways:

1. Bound to a registration token — every device that registers with the token
   inherits the token's type and group.
2. Manually from the device detail page or the update API.
3. Cleared via the update API using `clear_device_type` / `clear_device_group`.

## UI

Manage both from **Devices → Device Types** and **Devices → Device Groups** in
the organization menu. Each has a detail page: device types show Overview,
Devices, and Artifacts tabs; device groups show Overview, Devices, and Apps (the
apps on the group's devices, each linked to its Deploy). The
create/edit/delete controls are only shown to owners and admins.

Device types are grouped by family, and each shows the board maker's logo (a neutral icon for x86 and Other) with the badge on its bottom edge. The same icon
appears in the device list, on the device page and on pending enrollment requests. The device
page's **Board** panel says when a board is not tested yet and lists what the device reported it
cannot do (`capabilities.unsupported`), with the reason; a missing reading gets a muted tile in
**Live resources** instead of disappearing.
