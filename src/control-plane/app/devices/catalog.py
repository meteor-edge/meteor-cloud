"""Built-in device types: the boards every organization starts with.

The catalog is data, not code paths. To support a new board, add a ``CatalogType`` to
``CATALOG`` (and a ``Family`` to ``FAMILIES`` if it starts a new family); nothing else
changes. Organizations get new entries on creation, and existing organizations get them
with ``python -m app.cli sync-device-types`` (also run by ``make seed``).

Each built-in type is an ordinary ``device_types`` row that users can edit or delete. The
row carries ``metadata.builtin = <key>``; the organization's ``device_type_catalog_offers``
remember which keys it was already offered, so a deleted built-in type is not added again.

Family names are the same as the agent's ``capabilities.board`` (contracts/device-agent-v1.md).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.devices.models import DeviceType, DeviceTypeCatalogOffer
from app.devices.naming import fit_length


@dataclass(frozen=True)
class Family:
    """A board family: picks the console icon and groups the Device Types page."""

    key: str
    label: str


FAMILIES: tuple[Family, ...] = (
    Family("raspberry-pi", "Raspberry Pi"),
    Family("jetson", "NVIDIA Jetson"),
    Family("beagleboard", "BeagleBoard"),
    Family("x86", "x86 PC"),
    Family("other", "Other"),
)
FAMILY_KEYS = frozenset(family.key for family in FAMILIES)

SUPPORT_TESTED = "tested"
SUPPORT_UNTESTED = "untested"


@dataclass(frozen=True)
class CatalogType:
    """One built-in device type. ``key`` is also its slug.

    ``reports`` are board models the hardware reports (``hardware_model``): the type must
    match each of them, and a type an organization already has that matches one of them
    stops this one from being added. ``match_models`` are extra leading words to match,
    for boards that report something other than their name.
    """

    key: str
    name: str
    family: str
    badge: str
    manufacturer: str | None
    model: str | None
    architecture: str
    description: str
    reports: tuple[str, ...] = ()
    match_models: tuple[str, ...] = ()
    support: str = SUPPORT_UNTESTED
    capabilities: dict[str, Any] = field(default_factory=dict)

    def metadata(self) -> dict[str, Any]:
        out: dict[str, Any] = {"builtin": self.key, "support": self.support}
        if self.match_models:
            out["match_models"] = list(self.match_models)
        return out


def _pi(key: str, name: str, badge: str, model: str, report: str, *, tested: bool = False) -> CatalogType:
    return CatalogType(
        key=key,
        name=name,
        family="raspberry-pi",
        badge=badge,
        manufacturer="Raspberry Pi",
        model=model,
        architecture="arm64",
        description="Raspberry Pi single-board computer",
        reports=(report,),
        support=SUPPORT_TESTED if tested else SUPPORT_UNTESTED,
    )


def _jetson(key: str, name: str, badge: str, model: str, *reports: str, match: tuple[str, ...] = ()) -> CatalogType:
    return CatalogType(
        key=key,
        name=name,
        family="jetson",
        badge=badge,
        manufacturer="NVIDIA",
        model=model,
        architecture="arm64",
        description="NVIDIA Jetson edge AI computer",
        reports=reports,
        match_models=match,
    )


# Keys of ``metadata`` the catalog owns: kept when a user replaces a built-in type's metadata.
BUILTIN_METADATA_KEYS = ("builtin", "support", "match_models")

# Reported models come from the boards' device trees (Linux arch/*/boot/dts) and from
# Raspberry Pi OS. A name is the leading words of what the board reports, so the type is
# suggested when a device enrolls (app/devices/naming.py, match_device_type).
CATALOG: tuple[CatalogType, ...] = (
    _pi("raspberry-pi-3", "Raspberry Pi 3", "3", "3", "Raspberry Pi 3 Model B Plus Rev 1.3"),
    _pi("raspberry-pi-4", "Raspberry Pi 4", "4", "4", "Raspberry Pi 4 Model B Rev 1.5", tested=True),
    _pi("raspberry-pi-5", "Raspberry Pi 5", "5", "5", "Raspberry Pi 5 Model B Rev 1.0", tested=True),
    _pi("raspberry-pi-400", "Raspberry Pi 400", "400", "400", "Raspberry Pi 400 Rev 1.0"),
    _pi("raspberry-pi-500", "Raspberry Pi 500", "500", "500", "Raspberry Pi 500 Rev 1.0"),
    _pi("raspberry-pi-zero-2-w", "Raspberry Pi Zero 2 W", "Z2W", "Zero 2 W", "Raspberry Pi Zero 2 W Rev 1.0"),
    _pi(
        "raspberry-pi-cm4",
        "Raspberry Pi Compute Module 4",
        "CM4",
        "Compute Module 4",
        "Raspberry Pi Compute Module 4 Rev 1.0",
    ),
    _pi(
        "raspberry-pi-cm5",
        "Raspberry Pi Compute Module 5",
        "CM5",
        "Compute Module 5",
        "Raspberry Pi Compute Module 5 Rev 1.0",
    ),
    _jetson("jetson-nano", "NVIDIA Jetson Nano", "Nano", "Jetson Nano", "NVIDIA Jetson Nano Developer Kit"),
    _jetson(
        "jetson-xavier-nx",
        "NVIDIA Jetson Xavier NX",
        "XNX",
        "Jetson Xavier NX",
        "NVIDIA Jetson Xavier NX Developer Kit",
        "NVIDIA Jetson Xavier NX Developer Kit (SD-card)",
    ),
    # Mainline reports "NVIDIA Jetson AGX Xavier Developer Kit"; some L4T releases "Jetson-AGX".
    _jetson(
        "jetson-agx-xavier",
        "NVIDIA Jetson AGX Xavier",
        "AGX X",
        "Jetson AGX Xavier",
        "NVIDIA Jetson AGX Xavier Developer Kit",
        "Jetson-AGX",
        match=("Jetson-AGX",),
    ),
    # "Super" is a JetPack power mode of the same board, not another type.
    _jetson(
        "jetson-orin-nano",
        "NVIDIA Jetson Orin Nano",
        "O-Nano",
        "Jetson Orin Nano",
        "NVIDIA Jetson Orin Nano Developer Kit",
        "NVIDIA Jetson Orin Nano Developer Kit Super",
        "NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super",
    ),
    _jetson(
        "jetson-orin-nx",
        "NVIDIA Jetson Orin NX",
        "O-NX",
        "Jetson Orin NX",
        "NVIDIA Jetson Orin NX Engineering Reference Developer Kit",
    ),
    _jetson(
        "jetson-agx-orin",
        "NVIDIA Jetson AGX Orin",
        "AGX O",
        "Jetson AGX Orin",
        "NVIDIA Jetson AGX Orin Developer Kit",
    ),
    # Some JetPack releases report "Jetson Thor", others "Jetson AGX Thor".
    _jetson(
        "jetson-agx-thor",
        "NVIDIA Jetson AGX Thor",
        "Thor",
        "Jetson Thor",
        "NVIDIA Jetson AGX Thor Developer Kit",
        "NVIDIA Jetson Thor Developer Kit",
    ),
    CatalogType(
        key="beaglebone-black",
        name="BeagleBone Black",
        family="beagleboard",
        badge="BBB",
        manufacturer="TI",
        model="AM335x BeagleBone Black",
        architecture="armv7",
        description="BeagleBoard single-board computer",
        reports=("TI AM335x BeagleBone Black",),
    ),
    CatalogType(
        key="beaglebone-ai-64",
        name="BeagleBone AI-64",
        family="beagleboard",
        badge="AI64",
        manufacturer="BeagleBoard.org",
        model="BeagleBone AI-64",
        architecture="arm64",
        description="BeagleBoard single-board computer",
        reports=("BeagleBoard.org BeagleBone AI-64",),
    ),
    CatalogType(
        key="beagleplay",
        name="BeaglePlay",
        family="beagleboard",
        badge="Play",
        manufacturer="BeagleBoard.org",
        model="BeaglePlay",
        architecture="arm64",
        description="BeagleBoard single-board computer",
        reports=("BeagleBoard.org BeaglePlay",),
    ),
    CatalogType(
        key="beagley-ai",
        name="BeagleY-AI",
        family="beagleboard",
        badge="Y-AI",
        manufacturer="BeagleBoard.org",
        model="BeagleY-AI",
        architecture="arm64",
        description="BeagleBoard single-board computer",
        reports=("BeagleBoard.org BeagleY-AI",),
    ),
    # PCs report vendor DMI names that vary too much to match: assigned by hand.
    CatalogType(
        key="x86-64-pc",
        name="x86-64 PC",
        family="x86",
        badge="PC",
        manufacturer=None,
        model=None,
        architecture="x86_64",
        description="Any 64-bit x86 PC, mini PC or virtual machine",
    ),
    CatalogType(
        key="asus-nuc-16-pro",
        name="ASUS NUC 16 Pro",
        family="x86",
        badge="NUC",
        manufacturer="ASUS",
        model="RNUC16GDKU76000U",
        architecture="x86_64",
        description="x86 edge server (Intel Core Ultra Series 3)",
        reports=("RNUC16GDKU76000U",),
    ),
)


def infer_family(
    *, name: str | None, manufacturer: str | None, model: str | None, architecture: str | None
) -> str | None:
    """The family a new device type most likely belongs to, or None when nothing says.

    Only for a type created without a family; a family that was set is never changed.
    """
    text = " ".join(item for item in (manufacturer, name, model) if item).lower()
    if "raspberry pi" in text:
        return "raspberry-pi"
    if "jetson" in text or "nvidia" in text:
        return "jetson"
    if "beagle" in text:
        return "beagleboard"
    if (architecture or "").lower() in {"x86_64", "amd64", "x86-64", "i386", "i686"}:
        return "x86"
    return None


def clashing_type(entry: CatalogType, existing: Sequence[DeviceType]) -> DeviceType | None:
    """The type the organization already has for this entry, by slug, name or board model.

    A type that fits one of the entry's reported models would tie with it, and a tie stops
    the type suggestion for that board, so the built-in type is left out.
    """
    for device_type in existing:
        if device_type.slug == entry.key or device_type.name.casefold() == entry.name.casefold():
            return device_type
        # Only a type at least as specific as the entry: a broad "Raspberry Pi" type fits
        # every Pi report, but each built-in Pi type wins over it, so nothing ties.
        if any(fit_length(report, device_type) >= _own_fit(entry, report) for report in entry.reports):
            return device_type
    return None


def _own_fit(entry: CatalogType, report: str) -> int:
    """How many leading words of ``report`` the entry itself fits (always > 0 by test)."""
    return fit_length(
        report,
        DeviceType(
            name=entry.name,
            slug=entry.key,
            manufacturer=entry.manufacturer,
            model=entry.model,
            metadata_=entry.metadata(),
        ),
    )


def install_catalog(
    session: Session, organization_id: Any, *, entries: Iterable[CatalogType] = CATALOG
) -> list[DeviceType]:
    """Add the built-in types this organization was never offered; return the new rows.

    Idempotent. A type that clashes with one the organization has is skipped but still
    marked offered, and that type gets the entry's family and badge when it has none.
    Flushes; the caller commits.
    """
    offered = set(
        session.scalars(
            select(DeviceTypeCatalogOffer.key).where(DeviceTypeCatalogOffer.organization_id == organization_id)
        )
    )
    existing = list(session.scalars(select(DeviceType).where(DeviceType.organization_id == organization_id)))
    created: list[DeviceType] = []
    for entry in entries:
        if entry.key in offered:
            continue
        session.add(DeviceTypeCatalogOffer(organization_id=organization_id, key=entry.key))
        offered.add(entry.key)
        clash = clashing_type(entry, existing)
        if clash is not None:
            # The organization's own type stands in for this one: give it the icon.
            if clash.family is None:
                clash.family = entry.family
                if clash.badge is None:
                    clash.badge = entry.badge
            continue
        device_type = DeviceType(
            organization_id=organization_id,
            name=entry.name,
            slug=entry.key,
            description=entry.description,
            manufacturer=entry.manufacturer,
            model=entry.model,
            architecture=entry.architecture,
            family=entry.family,
            badge=entry.badge,
            capabilities=dict(entry.capabilities),
            metadata_=entry.metadata(),
        )
        session.add(device_type)
        existing.append(device_type)
        created.append(device_type)
    session.flush()
    return created
