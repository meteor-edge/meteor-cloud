"""Hostname and upstream safety checks for public app endpoints."""

from __future__ import annotations

import ipaddress
import re

from app.core.exceptions import ValidationAppError
from app.tenancy.schemas import slugify

_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
# Names directly under the apps domain that would shadow platform or well-known hosts. Sites add
# their own with APPS_RESERVED_NAMES (e.g. hosts that already exist under the apps domain).
_RESERVED_HOSTS = frozenset(
    {
        "admin",
        "api",
        "app",
        "apps",
        "auth",
        "backend",
        "console",
        "dashboard",
        "docs",
        "ftp",
        "grafana",
        "help",
        "localhost",
        "login",
        "mail",
        "metadata",
        "mqtt",
        "mx",
        "ns",
        "ns1",
        "ns2",
        "postgres",
        "redis",
        "registry",
        "smtp",
        "sso",
        "status",
        "support",
        "traefik",
        "vpn",
        "wg",
        "www",
    }
)
_MAX_HOSTNAME_LENGTH = 253
# Of the name in front of the public ID. Leaves room in the DNS label (63) for a longer public ID.
MAX_APP_NAME_LENGTH = 50
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fe80::/10"),
)


class HostnameRejected(ValidationAppError):
    """A hostname that can never be used; ``reason`` says why (for the availability check)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__("invalid_hostname", message)
        self.reason = reason


def normalize_hostname(hostname: str) -> str:
    return hostname.strip().lower().rstrip(".")


def normalize_domain(apps_base_domain: str) -> str:
    return apps_base_domain.strip().lower().strip(".")


def app_name_label(value: str, number: int = 1) -> str:
    """An app name as the ``<name>`` of ``<name>-<public ID>``: ``team/Web Shop`` → ``web-shop``.

    A ``number`` above 1 is added for an app whose own name is taken (``web-shop-2``).
    """
    return numbered_name(slugify(value.rsplit("/", 1)[-1]) or "app", number)


def numbered_name(name: str, number: int) -> str:
    """``name`` as the user typed it (``plant--room`` too), with ``-<number>`` above 1."""
    suffix = f"-{number}" if number > 1 else ""
    return f"{name.lower()[: MAX_APP_NAME_LENGTH - len(suffix)].strip('-')}{suffix}"


def app_hostname(name: str, *, device_public_id: str, apps_base_domain: str) -> str:
    """``<name>-<public ID>.<apps domain>``."""
    return f"{name}-{device_public_id}.{normalize_domain(apps_base_domain)}"


# A Deploy to several devices publishes one address pattern; each device fills in its public ID.
PUBLIC_ID_PLACEHOLDER = "{public_id}"


def render_device_hostname(template: str, *, device_public_id: str) -> str:
    """``shop-{public_id}.example.com`` → ``shop-k7m2x.example.com`` for one device."""
    return normalize_hostname(template.replace(PUBLIC_ID_PLACEHOLDER, device_public_id))


def validate_hostname(
    hostname: str, *, apps_base_domain: str, device_public_id: str, reserved: frozenset[str] = frozenset()
) -> str:
    """Normalized hostname, or HostnameRejected.

    An address is ``<name>-<public ID>.<apps domain>``. The platform issues the IDs, so two devices
    (or organizations) never compete for one address.
    """
    domain = normalize_domain(apps_base_domain)
    value = normalize_hostname(hostname)
    if len(value) > _MAX_HOSTNAME_LENGTH:
        raise HostnameRejected("invalid", f"The address can have at most {_MAX_HOSTNAME_LENGTH} characters.")
    if not value.endswith(f".{domain}"):
        raise HostnameRejected("invalid", f"The address must end in .{domain}.")
    label = value[: -len(domain) - 1]
    if "." in label:
        raise HostnameRejected("invalid", f"Use one name without dots, e.g. shop-{device_public_id}.{domain}.")
    name = label.removesuffix(f"-{device_public_id}")
    if len(name) > MAX_APP_NAME_LENGTH or not _LABEL_RE.fullmatch(name):
        raise HostnameRejected(
            "invalid",
            "Use letters, digits and hyphens for the name, not starting or ending with a hyphen "
            f"(at most {MAX_APP_NAME_LENGTH} characters).",
        )
    if name.startswith("xn--"):
        # Marks an encoded international name; browsers refuse to open anything else.
        raise HostnameRejected("invalid", "A name cannot start with 'xn--'.")
    if label in _RESERVED_HOSTS or label in reserved:
        raise HostnameRejected("reserved", f"'{label}' is reserved. Choose another name.")
    if name == label:
        example = app_hostname(app_name_label(label), device_public_id=device_public_id, apps_base_domain=domain)
        raise HostnameRejected("no_device", f"The address must end in this device's public ID, e.g. {example}.")
    return value


def apps_certificate_domain(apps_base_domain: str) -> str:
    """The wildcard certificate that covers every ``<name>-<public ID>`` address."""
    return f"*.{normalize_domain(apps_base_domain)}"


def tls_domain(hostname: str) -> str:
    """Wildcard certificate that covers a hostname: the one of its parent domain.

    Addresses from before public IDs had more parts (``shop.<org>.<domain>``), so theirs differs from
    ``apps_certificate_domain``.
    """
    return "*." + hostname.split(".", 1)[1]


def assert_wireguard_upstream(host: str, *, client_cidr: str) -> None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValidationAppError("invalid_upstream", "Upstream host must be a WireGuard address.") from exc
    for blocked in _BLOCKED_NETWORKS:
        if address in blocked:
            raise ValidationAppError("invalid_upstream", "Upstream address is not allowed.")
    network = ipaddress.ip_network(client_cidr, strict=False)
    if address not in network:
        raise ValidationAppError("invalid_upstream", "Upstream address is outside the WireGuard client CIDR.")
