"""Deployment provider port.

MeteorCloud always owns the artifact catalog, Deploy API/UI, and local Deploy
history (``deployments`` / ``deployment_devices``).

``DeploymentProvider`` is only the *execution* engine:

* ``native`` — write desired software + MQTT wake-up (MeteorCloud agents)
* OS updates are not a provider: the native engine sends ``os_image`` releases and the
  Mender (standalone) or Kairos client on the device installs them (docs/fleet/os-updates.md)
* ``none`` — Deploy routes disabled

Releases stay in MeteorCloud regardless of provider. Switching
``DEPLOYMENT_PROVIDER`` changes where a Deploy is carried out, not whether
operators can upload artifacts or open the Deployments UI.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol


class DeploymentSnapshot:
    """Opaque deployment summary returned by a provider."""

    def __init__(
        self,
        *,
        id: str,
        status: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.id = id
        self.status = status
        self.metadata = metadata or {}


class DeviceSoftwareView:
    """Desired vs installed software for one workload on a device."""

    def __init__(
        self,
        *,
        workload_key: str,
        desired_deployment_id: uuid.UUID | None = None,
        installed_deployment_id: uuid.UUID | None = None,
        sync_status: str = "pending",
        health: str = "unknown",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.workload_key = workload_key
        self.desired_deployment_id = desired_deployment_id
        self.installed_deployment_id = installed_deployment_id
        self.sync_status = sync_status
        self.health = health
        self.metadata = metadata or {}


class DeploymentProvider(Protocol):
    """Execute a Deploy that MeteorCloud has already recorded.

    Implementations must not own the operator-facing artifact catalog or the
    Deployments list/detail UI. They receive a MeteorCloud ``deployment_id`` and
    may return a vendor-specific reference (stored as ``provider_ref``).
    """

    def deploy(
        self,
        *,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
        device_ids: list[uuid.UUID],
        rollout: dict[str, Any],
        created_by_user_id: uuid.UUID,
    ) -> str:
        """Apply the Deploy (its artifact and settings) to the given devices.

        Return a provider-specific reference (empty string when none). The
        MeteorCloud deployment row already exists before this is called.
        """
        ...

    def cancel(self, *, organization_id: uuid.UUID, deployment_id: uuid.UUID) -> None:
        """Cancel an in-progress deploy in the provider (and undo local apply if native)."""
        ...

    def retry_failed(
        self, *, organization_id: uuid.UUID, deployment_id: uuid.UUID, device_ids: list[uuid.UUID] | None = None
    ) -> None:
        """Re-queue failed devices (only ``device_ids``, when given) for the same Deploy."""
        ...

    def rollback(self, *, organization_id: uuid.UUID, deployment_id: uuid.UUID) -> str:
        """Deploy what devices ran before; return a new provider_ref if any."""
        ...

    def get_deployment(self, *, organization_id: uuid.UUID, deployment_id: uuid.UUID) -> DeploymentSnapshot:
        """Return provider-side status for the MeteorCloud deployment id."""
        ...

    def list_device_software(self, *, organization_id: uuid.UUID, device_id: uuid.UUID) -> list[DeviceSoftwareView]:
        """Return desired vs installed software for a device."""
        ...

    def apply_software_report(
        self, *, organization_id: uuid.UUID, device_id: uuid.UUID, report: dict[str, Any]
    ) -> None:
        """Apply an agent software status report (native agents; vendors may no-op)."""
        ...
