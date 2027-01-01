"""Names for a device on its local network.

- ``meteor-<public ID>.local``: the agent answers mDNS questions for it on the device's
  network, with whatever address DHCP gave the device.
- ``<public ID>.<LAN_DNS_ZONE>``: a public DNS name that answers with the device's private
  LAN address (``lan-dns`` serves the zone), for sensors that cannot use ``.local`` names.

Only private IPv4 addresses are published: a public or odd address in ``local_ip`` (an old
agent, a VPN) must never turn a public name into a pointer at someone else's machine.
"""

from __future__ import annotations

import ipaddress
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.devices.models import Device

# RFC 1918 and the shared range carrier-grade NAT and some mobile routers hand out.
_LAN_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)


def lan_dns_name(public_id: str, zone: str) -> str | None:
    zone = zone.strip().strip(".").lower()
    return f"{public_id}.{zone}" if zone else None


def lan_address(value: str | None) -> str | None:
    """The address when it is a private IPv4 LAN address, else None."""
    if not value:
        return None
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if not isinstance(address, ipaddress.IPv4Address):
        return None
    return str(address) if any(address in net for net in _LAN_NETWORKS) else None


class LanNameRecord(BaseModel):
    public_id: str
    ipv4: str


def lan_name_records(session: Session, *, seen_after: datetime) -> list[LanNameRecord]:
    """Enrolled, enabled devices seen since ``seen_after`` with a private LAN address."""
    rows = session.execute(
        select(Device.public_id, Device.local_ip)
        .where(
            Device.is_enabled.is_(True),
            Device.credential_hash.is_not(None),
            Device.local_ip.is_not(None),
            Device.last_seen_at >= seen_after,
        )
        .order_by(Device.public_id)
    ).all()
    records = []
    for public_id, local_ip in rows:
        address = lan_address(local_ip)
        if address:
            records.append(LanNameRecord(public_id=public_id, ipv4=address))
    return records
