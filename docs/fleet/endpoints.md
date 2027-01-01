# Application endpoints

A public address for one app on one device, under `APPS_BASE_DOMAIN`:

```text
<name>-<public ID>.<domain>      shop-k7m2x.meteor-edge.com
```

- **Name**: starts as the app's name and can be changed (letters, digits and hyphens, at most 50 characters).
- **Public ID**: five characters the platform gives each device when it is created (more if they ever run out). It is on the
  device page and in the device API (`public_id`). It stays the same when the device is renamed or
  registers again, and is never given to another device, even after this one is deleted.

Public IDs are unique across all organizations, so an address says which device serves it and two devices
never compete for one. An address without the device's public ID is refused (`reason` `no_device`).
The public ID is not a secret: an app that needs a login must have its own.

Addresses made before public IDs (with the organization, device name or MAC in them) keep working
and keep their own certificate until they are renamed. A slug an organization
renamed away from stays reserved for it, because such an address may still contain it.

Names that already exist under the domain go in `APPS_RESERVED_NAMES`.

One address per app port: two apps on the same device need different ports.
Upstream addresses are **derived** from the device’s WireGuard IP; clients
cannot pick an arbitrary destination.

## API

Requires `endpoint.read`. Create/update/delete need the matching
`endpoint.create|update|delete` permission (device-group scoped).

| Method | Path |
|--------|------|
| `GET` | `/api/v1/organizations/{org}/endpoints` (`device_id` filter) |
| `GET` | `/api/v1/organizations/{org}/endpoints/hostname-suggestion?app=[&device_id=]` |
| `GET` | `/api/v1/organizations/{org}/endpoints/hostname-check?device_id=&hostname=` |
| `POST` | `/api/v1/organizations/{org}/endpoints` |
| `GET` | `/api/v1/organizations/{org}/endpoints/{id}` |
| `PATCH` | `/api/v1/organizations/{org}/endpoints/{id}` |
| `DELETE` | `/api/v1/organizations/{org}/endpoints/{id}` |

`hostname-suggestion` returns `{apps_domain, hostname, available, device_public_id}`: `<app>-<public ID>`, with
a number added (`shop-2-k7m2x`) while that is taken. Without `device_id` only the domain is returned
(`hostname` empty), for naming a pattern for several devices.
`hostname-check` returns `{hostname, available, reason, message}` with
`reason` one of `available`, `taken`, `reserved`, `invalid`, `no_device`
(it does not end in this device's public ID). Pass
`endpoint_id` when renaming so the endpoint's own address counts as available.

Create body: `{ "device_id", "hostname", "port", "protocol": "http" }`.

Availability (`unknown` / `ready` / `unhealthy` / `offline`) is separate from
Deploy status. Traefik only sends traffic to **enabled** + **ready** endpoints; any other
endpoint keeps its hostname with a "This app is not running" page (HTTP 503), not the console. While an
app is installed or updated the page says so and reloads until the app answers; during an update the
address stays on the version that runs. Manual
endpoints (no workload or Deploy) are `ready` when the device’s WireGuard
session is active, otherwise `offline`.

MeteorHub apps with a web page get theirs at install ([MeteorHub](meteorhub.md)).

Optional on Deploy create, for `docker` or `docker_compose` artifacts (a `systemd` unit returns
`422 endpoint_requires_container` because it declares no port. Publish a systemd app by hand
from the device's endpoints panel if it serves HTTP). Every device that installs the app, or
already runs it, gets its own address:

```json
"endpoint": { "port": 80 }                                               // each device: the address it has, else <app>-<public ID>
"endpoint": { "hostname": "shop-k7m2x.meteor-edge.com", "port": 80 }    // one device only
"endpoint": { "hostname": "shop-{public_id}.meteor-edge.com", "port": 80 }   // any number of devices
```

`{public_id}` is the public ID of each device. Several devices with a fixed name return
`422 endpoint_hostname_not_unique`; an address that is taken or invalid returns `422 invalid_hostname` naming the
devices, before anything is written. Without a `hostname`, a device that already publishes the
app keeps its address; with one, its address is renamed to the new one.
The console's Deploy wizard asks for the name, filled in with the app's. Left as it is, devices that
already publish the app keep their address. It shows each device's address in the review, and lists
the ports the app maps on the device (and, for a container that maps none, offers to map one).

The URL is marked `ready` when the device reports that workload healthy. That can be while it still
watches the app, before the Deploy finishes. If
the process stops after install, the Deploy stays Succeeded but the URL is no
longer `ready` (Traefik stops routing it) until the agent reports it healthy again.

### Port rules

The upstream is `<device WireGuard IP>:<port>`, so `port` is the port **on the
device**. For a docker container that is the host side of `host:container`
(`"8080:80"` → publish `8080`). The API checks, on Deploy create:

| Code | When |
|------|------|
| `reserved_port` | The port is the device SSH port. |
| `endpoint_port_mismatch` | Container (or a stack from the stack builder) whose `ports` do not publish this device port on TCP, including one with no fixed host port (`"80"` alone, or no `ports`). An uploaded Compose file is not read. |
| `endpoint_port_loopback` | Docker binds the port to `127.0.0.1`/`::1` only; WireGuard cannot reach it. |
| `device_port_in_use` (409) | Another workload on a target device already uses the port: a docker host binding or another app's public address. Also raised for a container whose host ports clash, even without publishing. Devices that skip the Deploy (no runtime for its kind) are not checked. A docker `ports` entry may span at most 1023 host ports (`invalid_deploy_spec` otherwise), so every bound port is checked. |

The same workload never conflicts with itself: redeploying replaces it. If
the app already has a public address on the device, the Deploy keeps that
address and points it at the new Deploy instead of creating a second one.
Compose and systemd apps only declare a port through their endpoint, so a port
they bind without one is not checked; the agent reports the bind error.

## Reverse proxy

Traefik polls `GET /internal/routing/traefik` (internal token, not public).
No per-app file edit or Traefik restart. Disable or delete an endpoint and the
next poll stops sending traffic to it.

An address that is not ready, turned off, or on an offline device routes to a service with no
servers (503). With `ROUTING_ERROR_PAGE_URL` set (Compose: `http://console:80`, the default), a
502, 503 or 504 at an app address shows the console's `/app-unavailable.html` ("This app is not
running"), so a device that refuses or times out does too; `/app-installing.html` while a Deploy of the
app is not finished on a connected device. A subdomain of `PLATFORM_DOMAIN` with
no app address shows the same page (`apps-unknown` in `deploy/compose/traefik/dynamic.yml`) instead
of the console. Helm leaves `ROUTING_ERROR_PAGE_URL` empty: Traefik's own 503 text.

DNS: one wildcard `*.<APPS_BASE_DOMAIN>` to the gateway. Certificates (Traefik DNS-01, resolver
`letsencrypt-dns`): one wildcard `*.<domain>` for all apps of all organizations, so a new device or
organization needs no new one. `make aws-up`
sets `AWS_REGION` from `aws.region` and Traefik uses the instance role. Off AWS,
put a scoped key in the host env that may write `_acme-challenge.<domain>` itself, not only names
below it. Never commit either.

Every app depends on this one certificate, so keep Traefik's certificate storage when you rebuild a
server: Let's Encrypt issues the same certificate at most 5 times a week.

### When HTTPS is ready

With `APPS_TLS_CHECK_ADDRESS` set (Compose with `PLATFORM_DOMAIN`: `traefik:443`; Helm with
`connectivity.apps.proxy.enabled`: the apps proxy), the backend:

- asks for the certificate as soon as the first device joins the private network, so it is
  normally there before the first app. The routing document gets a route for it with no app behind
  it (`_certificate.<domain>`);
- checks every 15 seconds which certificates the proxy serves (hourly once one is ready), and returns
  `certificate_status` with each endpoint: `pending`, `ready`, or `delayed` after 5 minutes without one.
  The console shows "Setting up HTTPS" instead of a link until it is `ready`;
- has Traefik ask again for one that did not arrive, after 5, 10, 20 … minutes, at most every 6 hours
  (by itself Traefik asks again only when its routes change).

It looks at the name and end date on the certificate, not its issuer, so a staging or private CA also counts as
ready. When the setting is empty `certificate_status` is `null` and the console always shows the link.

`delayed` means that Let's Encrypt or the DNS provider refused. The reason is in the proxy's log:
`docker compose logs traefik | grep -i acme`. Usual causes: missing Route53 rights or the weekly limit above.

## Related

- [Device connectivity](connectivity.md)
- [Deployments](deployments.md)
