"""Environment values a Deploy keeps encrypted: never in its spec, the API or the audit log."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.core.secretbox import SecretBoxError, seal, unseal
from app.deployments.models import Deployment, DeploymentDevice, DeploymentDeviceStatus, DeploymentSecret
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.devices.models import Device


def _context(deployment_id: uuid.UUID, name: str) -> str:
    return f"deployment_secrets:{deployment_id}:{name}"


class DeploymentSecrets:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    def store(self, deployment_id: uuid.UUID, values: dict[str, str]) -> None:
        for name, value in values.items():
            sealed = seal(self.settings, value, context=_context(deployment_id, name))
            self.session.add(DeploymentSecret(deployment_id=deployment_id, name=name, sealed_value=sealed))
        self.session.flush()

    def values(self, deployment_id: uuid.UUID) -> dict[str, str]:
        try:
            return {
                row.name: unseal(self.settings, row.sealed_value, context=_context(deployment_id, row.name))
                for row in self.session.scalars(
                    select(DeploymentSecret).where(DeploymentSecret.deployment_id == deployment_id)
                )
            }
        except SecretBoxError as exc:
            raise AppError(
                "secrets_unreadable",
                "The secrets of this deploy cannot be decrypted (was the encryption key changed?). Set them again.",
                status_code=409,
            ) from exc

    def for_device(self, *, device: Device, workload_key: str, deployment_id: uuid.UUID) -> dict[str, str]:
        """Only for a Deploy an operator put on this device: the desired one, or one it ran (a rollback)."""
        deployment = self.session.get(Deployment, deployment_id)
        if deployment is None or deployment.organization_id != device.organization_id:
            raise NotFoundError("deployment_not_found", "Deployment was not found.")
        row = self.session.scalar(
            select(DeviceSoftware).where(
                DeviceSoftware.device_id == device.id, DeviceSoftware.workload_key == workload_key
            )
        )
        if (
            row is None
            or row.desired_deployment_id is None
            or row.sync_status == SoftwareSyncStatus.CANCELLED.value
            or (row.desired_deployment_id != deployment_id and not self._ran(device, deployment_id))
            or deployment.workload_key != workload_key
        ):
            raise NotFoundError("deployment_not_found", "Deployment was not found.")
        return self.values(deployment_id)

    def _ran(self, device: Device, deployment_id: uuid.UUID) -> bool:
        return (
            self.session.scalar(
                select(DeploymentDevice.id)
                .where(
                    DeploymentDevice.device_id == device.id,
                    DeploymentDevice.deployment_id == deployment_id,
                    DeploymentDevice.status == DeploymentDeviceStatus.SUCCEEDED.value,
                )
                .limit(1)
            )
            is not None
        )
