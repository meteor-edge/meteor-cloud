# Device types and groups

Device types and device groups are organization-scoped catalogs used to classify
and organize devices. They are optional: a device can register without either.

## Device types

A **device type** is a hardware model (e.g. "Raspberry Pi 4", "Jetson Orin").
Each type has:

- `name` — unique within the organization (case-insensitive)
- `slug` — unique within the organization; derived from the name when omitted
- `description`, `manufacturer`, `model`, `architecture` — optional text
- `capabilities` and `metadata` — optional JSON objects

Responses also include `device_count` and `artifact_count`.

### Host access

`capabilities.stack` says what [stacks](artifacts.md#stacks) and single containers
([Run an app](../registry.md#run-an-app), or any `docker` Deploy with `devices`, `binds` or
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

## Assigning devices

Devices are assigned a type/group in three ways:

1. Bound to a registration token — every device that registers with the token
   inherits the token's type and group.
2. Manually from the device detail page or the update API.
3. Cleared via the update API using `clear_device_type` / `clear_device_group`.

## UI

Manage both from **Devices → Device Types** and **Devices → Device Groups** in
the organization menu. Each has a detail page: device types show Overview,
Devices, and Artifacts tabs; device groups show Overview and Devices. The
create/edit/delete controls are only shown to owners and admins.
