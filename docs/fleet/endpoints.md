# Application endpoints

A public address for one app on one device. Two forms, both under
`APPS_BASE_DOMAIN` (for example `meteor-edge.com`):

| Form | Example | Who picks it |
|------|---------|--------------|
| **Suggested** `<app>.<device>.<org>.<domain>` | `shop.kiosk-12.acme.meteor-edge.com` | the platform, from the app (artifact), device and organization names; a number is added (`shop-2`) while it is taken |
| **Name + device** `<name>-<mac>.<org>.<domain>` | `shop-2b7e0b.acme.meteor-edge.com` | the user picks the name; it must end in the device's MAC suffix (or `-<device name>`); checked before saving |

The organization is part of every address, so names never collide between
organizations: an organization can only use addresses that end in its own
organization name and name the device: a suggested address has the device as its own part, and
any other must end in `-<mac>` (the last six hex digits of the device's MAC, `device_part` below)
or `-<device name>`. So two devices never compete for one address, and an address says which
device serves it. `shop.acme.meteor-edge.com` is refused (`reason` `no_device`); an endpoint made
before this rule keeps its address until it is renamed.
"Taken" means another endpoint in your organization already has that address.
An organization whose slug is reserved (`www`, `api`, `admin`, `console`, …, plus
`APPS_RESERVED_NAMES`) can't use `<name>-<mac>.<org>` names, only suggested addresses.

**Short names.** A single-company install can set `APPS_ALLOW_SHORT_NAMES=true`
(Helm: `connectivity.apps.allowShortNames`) to also allow `<name>-<mac>.<domain>`.
These are first come, first served across all organizations, and reserved names
are refused. It is off by default. Endpoints that already have a short name keep
it either way; the rule applies when an address is created or changed.

An organization's addresses don't change when its slug is renamed: they keep
working under the old slug, and new addresses must use the new one. The old slug
stays reserved so no other organization can publish under it. The same
organization can rename back to it, and it is freed when the organization is deleted.
New slugs can have at most 63 characters, the length of one DNS label.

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

`hostname-suggestion` returns `{apps_domain, custom_domain, hostname, available, device_part}`;
`device_part` is what `{mac}` is for that device (`2b7e0b`), so a single device can use the same
`<name>-<mac>.<org>.<domain>` form as a Deploy to many: the console offers it first, on the
device's **Public URLs** panel and in the Deploy wizard, and checks it as you type;
`custom_domain` is the domain such a name goes under. Without `device_id` only the domains
are returned (`hostname` empty), for naming a pattern for several devices.
`hostname-check` returns `{hostname, available, reason, message}` with
`reason` one of `available`, `taken`, `reserved`, `invalid`, `not_yours`, `no_device`
(an address of another device or organization). Pass
`endpoint_id` when renaming so the endpoint's own address counts as available.

Create body: `{ "device_id", "hostname", "port", "protocol": "http" }`.

Availability (`unknown` / `ready` / `unhealthy` / `offline`) is separate from
Deploy status. Traefik only sends traffic to **enabled** + **ready** endpoints; any other
endpoint keeps its hostname with a "This app is not running" page (HTTP 503), not the console. Manual
endpoints (no workload or Deploy) are `ready` when the device’s WireGuard
session is active, otherwise `offline`.

Optional on Deploy create, for `docker` or `docker_compose` artifacts (a `systemd` unit returns
`422 endpoint_requires_container` because it declares no port. Publish a systemd app by hand
from the device's endpoints panel if it serves HTTP). Every device that installs the app, or
already runs it, gets its own address:

```json
"endpoint": { "port": 80 }                                          // each device: kept or suggested address
"endpoint": { "hostname": "shop-2b7e0b.acme.meteor-edge.com", "port": 80 } // one device only
"endpoint": { "hostname": "shop-{mac}.acme.meteor-edge.com", "port": 80 } // any number of devices
```

`{mac}` is the last six hex digits of the device's primary MAC, as in default device names
(`dc:a6:32:2b:7e:0b` → `shop-2b7e0b.acme.meteor-edge.com`); a device with no MAC uses the end
of its serial, else its name. `{device}` is the device name as one DNS label. A pattern under
`<org>.<domain>` needs one certificate for the whole fleet; suggested addresses need one per
device. Several devices with a fixed name return `422 endpoint_hostname_not_unique`; an address
that is taken, invalid or the same for two devices returns `422 invalid_hostname` naming the
devices, before anything is written. Without a `hostname`, a device that already publishes the
app keeps its address; with one, its address is renamed to the new one.
The console's Deploy wizard offers **App name + device MAC** for several devices, shows each
device's address in the review, and lists the ports the app maps on the device (and, for a
container that maps none, offers to map one).

The URL is not marked `ready` until that workload is in-sync and healthy. If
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
running"), so a device that refuses or times out does too. A subdomain of `PLATFORM_DOMAIN` with
no app address shows the same page (`apps-unknown` in `deploy/compose/traefik/dynamic.yml`) instead
of the console. Helm leaves `ROUTING_ERROR_PAGE_URL` empty: Traefik's own 503 text.

DNS: one wildcard `*.<APPS_BASE_DOMAIN>` to the gateway; it answers for every
depth, so it covers both forms. Certificates (Traefik DNS-01, resolver
`letsencrypt-dns`): one wildcard `*.<org>.<domain>` per organization with custom
names, one `*.<device>.<org>.<domain>` per device with published apps, and
`*.<domain>` if short names are used. Each takes a minute or two to arrive. Let's Encrypt allows about 50 new
certificates per registered domain per week (renewals excluded); ask for a
higher limit before onboarding more devices than that per week. `make aws-up`
sets `AWS_REGION` from `aws.region` and Traefik uses the instance role. Off AWS,
put a scoped key in the host env. Never commit either.

### When HTTPS is ready

With `APPS_TLS_CHECK_ADDRESS` set (Compose with `PLATFORM_DOMAIN`: `traefik:443`; Helm with
`connectivity.apps.proxy.enabled`: the apps proxy), the backend:

- asks for an organization's certificate as soon as its first device joins the private network, so it is
  normally there before the first app. The routing document gets a route for it with no app behind
  it (`_certificate.<org>.<domain>`). A per-device certificate is still asked for by the first app
  with a suggested address;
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
