# Releases

A **release** is a version of software you can deploy to devices later: a name,
version, kind (`systemd`, `docker`, `docker_compose`, or `os_image` for an A/B OS
update), optional artifact, and kind-specific install spec.

Releases are organization-scoped. They reference [artifacts](artifacts.md) by ID
when the kind needs a file (systemd unit, compose bundle, or docker tarball).
A docker release may omit an artifact and pull `spec.image` on the device instead.

Each device tracks **desired** vs **installed** software (`GET
.../devices/{id}/software`). Desired state is set when you [Deploy](deployments.md);
agents report installed state over heartbeat. See [Heartbeat](heartbeat.md).

## API

Reading requires `artifact.read`. Creating and updating require `artifact.create`
/ `artifact.update`. Deleting requires `artifact.delete`.

| Method | Path | Notes |
|--------|------|-------|
| `GET` | `/api/v1/organizations/{org}/releases` | Filters: `kind`, `version`, `search`, `artifact_id`, `page`, `page_size`. Each item includes `artifact` (`id`, `name`, `version`, `type`, `file_name`) or `null` |
| `POST` | `/api/v1/organizations/{org}/releases` | JSON: `name`, `version`, `kind`, optional `artifact_id`, `description`, `spec` |
| `GET` | `/api/v1/organizations/{org}/releases/{id}` | |
| `PATCH` | `/api/v1/organizations/{org}/releases/{id}` | `description` and/or `spec` |
| `DELETE` | `/api/v1/organizations/{org}/releases/{id}` | |

### Spec by kind

| Kind | Artifact | Spec |
|------|----------|------|
| `systemd` | type `systemd` (required) | `unit_name` (required), `start` (default true) |
| `docker` | type `docker` tarball **or** none if pulling | `container_name`, and either `image` or an artifact |
| `docker_compose` | type `docker_compose` (required) | `project_name`, optional `env`, `registry_images` |
| `os_image` | type `os_update` (a `.mender` file) for `engine: mender`; none for `engine: kairos` | `engine`, `artifact_name`, optional `compatible_device_types`, `min_agent_version`, `commit_timeout_seconds`; Kairos: `registry: meteorcloud` + `image`. See [OS updates](os-updates.md) |

Every app kind also takes an optional `health_check`: devices wait for the update to be healthy
and roll back to their previous release if it is not. See [automatic rollback](rollback.md).
`os_image` releases have their own check after the reboot (`commit_timeout_seconds`).

Uniqueness is per organization on kind + name + version (case-insensitive).

## UI

**Releases** in the organization menu lists releases and lets you create one by
choosing a **deployment type**:

- **systemd service** — a Linux unit
- **Single container** — one container via `docker run`
- **Compose application** — an app run with Docker Compose (one or more services)

Then fill the matching artifact and install fields. The same flow can grow new
kinds later (for example AI models) without a separate wizard.

Releases and artifacts link both ways in the console:

- The **Releases** list has an **Artifact** column that opens that artifact
  (image-only docker releases show the image instead).
- The **Artifacts** list shows **Used by** (`release_count` in the API) linking
  to the releases filtered by that artifact, and a **Create release** action for
  systemd, docker and compose artifacts that opens the create dialog with the
  kind and artifact preselected.
- An artifact used by a release cannot be deleted (`409 artifact_in_use`); the
  Delete button is disabled until those releases are deleted.

## Apply notes

- **systemd** — the agent's root helper installs the unit under
  `/etc/systemd/system`, then `daemon-reload` / `enable` / `restart` when `start`
  is true ([Deploy](../meteorcli-go.md#deploy)).
- **docker** — pull `spec.image` and/or `docker load` a tarball, then
  `docker run`. When the release is saved, MeteorCloud resolves the image tag on a
  public registry to its digest and stores it as `spec.image_digest`; devices then run
  `image@sha256:…`, so every device gets the same bytes even if the tag moves. You can
  also give `image_digest` (or `image@sha256:…`) yourself, for private registries.
  `RELEASE_RESOLVE_IMAGE_DIGESTS=false` turns the lookup off;
  `RELEASE_REQUIRE_IMAGE_DIGESTS=true` refuses releases that cannot be pinned.
  With `"registry": "meteorcloud"` the image comes from the organization's own
  [registry](../registry.md#deploy-to-devices). Optional: `volumes`, `resources`.
- **docker_compose** — materialize YAML/zip and `docker compose up -d`. List the images that
  are in the organization's registry in `registry_images` (`["web:1.0"]`) and use their full
  names in the compose file (`registry.example.com/<org>/web:1.0`). They are pinned to their
  digests when the release is saved; the device pulls those digests before `compose up`.
  Do not set `pull_policy: always` on them: Compose itself is not signed in.

## Deployment provider

Releases always live in MeteorCloud. Who **executes** a Deploy is selected with
`DEPLOYMENT_PROVIDER` (`native` or `none`). See
[Deployments](deployments.md).
