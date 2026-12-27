"""MeteorHub: browse the catalog, check which devices fit an app, and install it.

An install renders the app (and the apps it needs: the local broker, the bridge) into a
Compose stack, stores it as an organization artifact marked with ``hub_app`` (hidden from
the Artifacts list), and starts an ordinary Deploy of it to one device. The same rendered
stack is the same artifact, so installing an app again with the same settings changes nothing.
"""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import secrets
import uuid
from functools import cached_property
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.applications.models import Application
from app.artifacts.kinds import ArtifactKind, ArtifactSource, stack_host_needs, validate_artifact_spec
from app.artifacts.models import Artifact
from app.artifacts.service import build_storage_key
from app.artifacts.stack_bundles import BUNDLE_CONTENT_TYPE, BUNDLE_FILE_NAME, build_bundle
from app.artifacts.stacks import COMPOSE_CONTENT_TYPE, COMPOSE_FILE_NAME
from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationAppError
from app.core.secretbox import seal, unseal
from app.deployments.models import Deployment, DeploymentDevice
from app.deployments.schemas import DeploymentCreate, DeployTarget, EndpointSpec
from app.deployments.secrets import DeploymentSecrets
from app.deployments.service import DeploymentService
from app.deployments.software_models import DeviceSoftware, SoftwareHealth, SoftwareSyncStatus
from app.device_actions.models import KIND_WORKLOAD_UNINSTALL
from app.device_actions.service import DeviceActionService, advertised_actions
from app.devices.models import Device, DeviceType
from app.devices.status import offline_cutoff
from app.endpoints.certificates import certificate_status
from app.endpoints.models import ApplicationEndpoint
from app.hub.catalog import HubApp, catalog, local_bus_users
from app.hub.catalog import HubService as HubAppService
from app.hub.models import HubLocalLogin, HubPublishedApp
from app.hub.published import HubCatalog, version_key
from app.hub.render import FormError, RenderedStack, pick_variant, platform_values, render
from app.hub.schemas import (
    HubAppDetail,
    HubAppSummary,
    HubDeviceFit,
    HubInstalledApp,
    HubInstalledDetail,
    HubInstallResponse,
    HubInstallStep,
    HubLicense,
    HubPreviewResponse,
    HubRollbackResponse,
    HubUninstallResponse,
)
from app.identity.models import User
from app.ports.registry import RegistryUnavailableError
from app.ports.storage import ObjectStorage
from app.registry.catalog import hub_image_digest
from app.registry.images import image_architecture
from app.registry.models import HUB_NAMESPACE
from app.tenancy.models import OrganizationMembership

logger = logging.getLogger(__name__)

# The MeteorCloud application the bridge sends the hub apps' data as (contracts/data-plane-v1.md).
BRIDGE_APPLICATION = "meteorhub-bridge"
BRIDGE_PERMISSIONS = {
    "publish": ["things.**", "bridge.status"],
    "subscribe": [],
    "read": [],
    "receive_commands": False,
    "send_commands": [],
}
_ARM_VERSIONS = {"armv6": 6, "armv6l": 6}


def hub_architecture(device_architecture: str | None) -> str | None:
    """The catalog's name for what the device runs (amd64, arm64, armv7), or "" when nothing
    in the catalog runs there (ARMv6, 32-bit x86), or None when the device never said."""
    if not device_architecture:
        return None
    architecture = image_architecture(device_architecture)
    if architecture in {"amd64", "arm64"}:
        return architecture
    if architecture == "arm":
        return "" if device_architecture.strip().lower() in _ARM_VERSIONS else "armv7"
    return ""


def _install_order(apps: dict[str, HubApp], slug: str) -> list[HubApp]:
    """The app's required apps first (each once), then the app."""
    order: list[HubApp] = []

    def visit(name: str) -> None:
        app = apps[name]
        for needed in app.requires.apps:
            visit(needed)
        if app not in order:
            order.append(app)

    visit(slug)
    return order


def _platform_image_versions() -> dict[str, str]:
    """The images built with MeteorCloud, and the version of the shipped app each belongs to."""
    return {s.image: app.version for app in catalog().values() for s in app.stack.services if s.platform_image}


def _latest(app: HubApp | None, installed: str) -> str:
    """The catalog's version, or the installed one when that is newer (a published version since removed)."""
    if app is None or version_key(installed) > version_key(app.version):
        return installed
    return app.version


def _icon(folder: Path) -> str:
    data = (folder / "icon.svg").read_bytes()
    return "data:image/svg+xml;base64," + base64.b64encode(data).decode()


def _summary(app: HubApp, hub: HubCatalog) -> dict[str, Any]:
    apps = hub.apps
    return {
        "slug": app.slug,
        "title": app.title,
        "summary": app.summary,
        "categories": app.categories,
        "version": app.version,
        "maturity": app.maturity,
        "hidden": app.hidden,
        "license": HubLicense(spdx=app.license.spdx, notes=app.license.notes),
        "homepage": app.homepage,
        "architectures": list(app.architectures),
        "requires_apps": [item.slug for item in _install_order(apps, app.slug)[:-1]],
        "memory_mb": app.requires.memory_mb,
        "disk_mb": app.requires.disk_mb,
        "sends_data": app.data is not None,
        "web": app.web,
        "icon": _icon(hub.folder(app.slug)),
        "published": hub.entries[app.slug].published,
    }


class HubService:
    def __init__(self, deployments: DeploymentService, storage: ObjectStorage, settings: Settings) -> None:
        self.session: Session = deployments.session
        self.deployments = deployments
        self.authz = deployments.authz
        self.audit = deployments.audit
        self.storage = storage
        self.settings = settings

    @cached_property
    def _own_images(self) -> dict[str, str]:
        """What _platform_image found, asked once per request."""
        return {}

    @cached_property
    def hub(self) -> HubCatalog:
        """Shipped and published apps, read once per request."""
        return HubCatalog(self.session)

    # ------------------------------------------------------------------ catalog
    def list_apps(self, *, actor: User, organization_id: uuid.UUID) -> list[HubAppSummary]:
        self._membership(actor, organization_id, "hub.read")
        hub = self.hub
        return [
            HubAppSummary(**_summary(entry.app, hub))
            for entry in sorted(hub.entries.values(), key=lambda item: (item.app.hidden, item.app.title.lower()))
            if entry.listed
        ]

    def get_app(self, *, actor: User, organization_id: uuid.UUID, slug: str) -> HubAppDetail:
        self._membership(actor, organization_id, "hub.read")
        app = self._app(slug)
        folder = self.hub.folder(slug)
        return HubAppDetail(
            **_summary(app, self.hub),
            readme=(folder / "README.md").read_text(encoding="utf-8"),
            license_text=(folder / app.license.file).read_text(encoding="utf-8"),
            form=app.form,
            variants=[variant.key for variant in app.variants],
        )

    # ------------------------------------------------------------------ fit
    def preview(
        self, *, actor: User, organization_id: uuid.UUID, slug: str, device_ids: list[uuid.UUID]
    ) -> HubPreviewResponse:
        membership = self._membership(actor, organization_id, "hub.read")
        app = self._app(slug)
        fits = []
        for device_id in dict.fromkeys(device_ids):
            device = self._device(membership, device_id)
            fit = self._fit(app, device)
            if app.web and self.authz.check(membership, "endpoint.read", device_group_id=device.device_group_id):
                address = self._current_endpoint(device, app)
                fit.web_address_off = not address.enabled if address is not None else fit.installed_version is not None
            fits.append(fit)
        return HubPreviewResponse(app=app.slug, version=app.version, devices=fits)

    def _fit(self, app: HubApp, device: Device) -> HubDeviceFit:
        installed = self._installed(device, app)
        fit = HubDeviceFit(
            device_id=device.id,
            device_name=device.name,
            can_install=True,
            installed_version=installed.hub_version if installed is not None else None,
        )
        reason = self._unfit_reason(app, device)
        if reason is not None:
            fit.can_install, fit.reason = False, reason
            return fit
        variant = self._variant(app, device)
        fit.variant = variant.key if variant is not None else None
        return fit

    def _unfit_reason(self, app: HubApp, device: Device) -> str | None:
        if not device.is_enabled:
            return f"{device.name} is disabled."
        for item in _install_order(self.hub.apps, app.slug):
            reason = self._unfit_one(item, device)
            if reason is not None:
                return reason
        return None

    def _unfit_one(self, app: HubApp, device: Device) -> str | None:
        if any(service.platform_image and not self._platform_image(service.image) for service in app.stack.services):
            return (
                f"{app.title} uses an image built with MeteorCloud, and this server does not have it yet. "
                "Run make up on the server again: it builds the image. Or set HUB_PLATFORM_IMAGE_TAG to a release "
                f"(in this server's own registry its images must be under {HUB_NAMESPACE}/)."
            )
        architecture = hub_architecture(device.architecture)
        if architecture is not None and architecture not in app.architectures:
            return f"{app.title} runs on {', '.join(app.architectures)}; {device.name} is {device.architecture}."
        unsupported = self.deployments.unsupported_reason(device, "docker_compose")
        if unsupported is not None:
            return unsupported
        spec: dict[str, Any] = {"project_name": app.project_name, "local_bus": app.stack.local_bus}
        if any(service.secret_env for service in app.stack.services):
            spec["secret_env"] = ["X"]
        if any(self._own_registry(service) for service in app.stack.services):
            spec["registry_images"] = ["X"]
        missing = self.deployments.missing_feature(device, spec)
        if missing is not None:
            return missing
        caps = (device.metadata_ or {}).get("capabilities")
        features = caps.get("deploy_features") if isinstance(caps, dict) else None
        if isinstance(features, list):
            lacking = sorted(set(app.requires.agent_features) - set(features))
            if lacking:
                return f"The agent on {device.name} is too old for {app.title}. Update meteorcli on the device."
        if any(service.network_mode == "host" for service in app.stack.services):
            refused = self.deployments._host_access_mismatch(device, [("host_network", app.title)])
            if refused is not None:
                return refused
        if app.variants and self._variant(app, device) is None:
            return f"There is no build of {app.title} for {device.name}'s hardware."
        return None

    def _variant(self, app: HubApp, device: Device):
        if not app.variants:
            return None
        device_type = self.session.get(DeviceType, device.device_type_id) if device.device_type_id else None
        caps = (device.metadata_ or {}).get("capabilities")
        caps = caps if isinstance(caps, dict) else {}
        board = caps.get("board") if isinstance(caps.get("board"), str) else None
        flags = {name for name, value in caps.items() if value is True}
        return pick_variant(
            app,
            family=device_type.family if device_type is not None else board,
            board=board,
            architecture=hub_architecture(device.architecture),
            capabilities=flags,
        )

    # ------------------------------------------------------------------ install
    def install(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        slug: str,
        device_id: uuid.UUID,
        values: dict[str, Any],
        web: bool | None = None,
        web_hostname: str | None = None,
        web_name: str | None = None,
    ) -> HubInstallResponse:
        membership = self._membership(actor, organization_id, "hub.install")
        app = self._app(slug)
        if app.hidden:
            raise ValidationAppError("hub_app_not_installable", f"{app.title} is installed with the apps that need it.")
        if web_hostname and web_name:
            raise ValidationAppError("invalid_hostname", "Give either the whole address or only its name.")
        if app.web is None and (web or web_hostname or web_name):
            raise ValidationAppError("hub_app_has_no_web", f"{app.title} has no web page to give an address.")
        device = self._device(membership, device_id)
        return self._install(
            actor,
            membership,
            app,
            device,
            values,
            action="hub.install",
            web=web,
            web_hostname=web_hostname,
            web_name=web_name,
        )

    def update(self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID, slug: str) -> HubInstallResponse:
        """Install the catalog's current version of an installed app, with its settings and passwords."""
        membership = self._membership(actor, organization_id, "hub.install")
        app = self._app(slug)
        device = self._device(membership, device_id)
        self._lock_device(device)
        current = self._installed(device, app)
        if current is None:
            raise NotFoundError("hub_app_not_installed", f"{device.name} does not run {app.title}.")
        given = (current.metadata_ or {}).get("hub_values")
        if given is None:
            # Installed before settings were kept: the catalog defaults could undo what the user chose.
            raise ValidationAppError(
                "hub_settings_needed",
                f"MeteorCloud does not know the settings {app.title} runs with. Open its settings and install again.",
            )
        # Fields and table columns this version no longer has are left out.
        stored = {f.name: given[f.name] for f in app.form if f.name in given}
        for f in app.form:
            rows = stored.get(f.name)
            if f.type == "table" and isinstance(rows, list):
                columns = {column.name for column in f.columns}
                stored[f.name] = [
                    {k: v for k, v in row.items() if k in columns} if isinstance(row, dict) else row for row in rows
                ]
        try:
            # An update keeps the web address the app has (if still on when its Deploy is made), and adds none.
            web = None if self._url(device, app) else False
            return self._install(actor, membership, app, device, stored, action="hub.update", web=web)
        except ValidationAppError as exc:
            if exc.code != "hub_form_invalid":
                raise
            raise ValidationAppError(
                "hub_settings_needed",
                f"{app.title} {app.version} needs new settings ({exc.message}). Open its settings and install again.",
            ) from exc

    def installed_app(
        self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID, slug: str
    ) -> HubInstalledDetail:
        """An installed app's settings (never its passwords: only which ones are set)."""
        membership = self._membership(actor, organization_id, "hub.read")
        app = self._app(slug)
        device = self._device(membership, device_id)
        current = self._installed(device, app)
        if current is None:
            raise NotFoundError("hub_app_not_installed", f"{device.name} does not run {app.title}.")
        row = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=app.project_name)
        assert row is not None and row.desired_deployment_id is not None
        secrets = DeploymentSecrets(self.session, self.settings).values(row.desired_deployment_id)
        return HubInstalledDetail(
            app=app.slug,
            version=current.hub_version or "",
            latest_version=_latest(app, current.hub_version or ""),
            device_id=device.id,
            device_name=device.name,
            deployment_id=row.desired_deployment_id,
            sync_status=row.sync_status,
            values=(current.metadata_ or {}).get("hub_values") or {},
            passwords_set=sorted(
                field.name for field in app.form if field.type == "password" and secrets.get(field.name.upper())
            ),
            url=self._url(device, app)
            if self.authz.check(membership, "endpoint.read", device_group_id=device.device_group_id)
            else None,
        )

    def rollback(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        slug: str,
        deployment_id: uuid.UUID | None = None,
    ) -> HubRollbackResponse:
        """Go back to the earlier version that worked on the device, with the settings it had then.

        Only the app itself: the broker and the bridge stay as they are. The device's own rollback
        after a failed health check already runs that version; this makes it the desired one too.
        ``deployment_id`` is the one the user saw: refused when another one took its place since.
        """
        membership = self._membership(actor, organization_id, "hub.install")
        app = self._app(slug)
        if app.hidden:
            raise ValidationAppError("hub_app_not_installable", f"{app.title} goes back with the apps that need it.")
        device = self._device(membership, device_id)
        # Waits for an install, an update or an uninstall on the device, then reads what it left.
        self._lock_device(device)
        if self._installed(device, app) is None:
            raise NotFoundError("hub_app_not_installed", f"{device.name} does not run {app.title}.")
        desired = self._desired_deployment(device, app)
        # The Deploy before the device's row, as an uninstall or a cancel locks them: the other way round,
        # the two could wait for each other. Then look again: the lock may have waited for one of them.
        deployment = self.deployments._lock_deployment(desired) if desired is not None else None
        row = self._lock(device, app)
        if (
            deployment is None
            or row is None
            or row.desired_deployment_id != deployment.id
            or deployment_id not in (None, deployment.id)
        ):
            raise ConflictError(
                "hub_app_changed",
                f"{app.title} on {device.name} was changed meanwhile. Look at the list again, then roll back.",
            )
        previous = self._previous(deployment, device.id)
        if previous is None:
            raise ValidationAppError(
                "hub_no_previous_version",
                f"{device.name} has no earlier working version of {app.title} to go back to.",
            )
        # Paused is allowed: the device may already run the version that does not work.
        if deployment.status == "in_progress":
            raise ConflictError(
                "hub_install_in_progress",
                f"{app.title} is still being installed on {device.name}. Wait for it to finish, then roll back.",
            )
        others = self.session.scalar(
            select(DeploymentDevice.id)
            .where(
                DeploymentDevice.deployment_id == deployment.id,
                DeploymentDevice.device_id != device.id,
                # The devices a rollback of the Deploy would move (as DeploymentService rolls back).
                DeploymentDevice.activated_at.isnot(None),
                DeploymentDevice.status != "skipped",
            )
            .limit(1)
        )
        if others is not None:
            # A rollback acts on the whole Deploy: every device of it would go back, not this one alone.
            raise ValidationAppError(
                "hub_rollback_shared",
                f"{app.title} on {device.name} came with a deployment to several devices. Roll that deployment "
                "back on its page.",
            )
        self._hold_published(device, app)
        version = previous.hub_version or ""
        result = self.deployments.rollback_deployment(
            actor=actor, organization_id=organization_id, deployment_id=deployment.id
        )
        if not result.deployments:
            failed = result.failed[0] if result.failed else None
            raise ValidationAppError(
                failed.code if failed else "hub_no_previous_version",
                failed.message if failed else f"{device.name} has nothing to go back to.",
            )
        try:
            # The rollback Deploy is already committed: a failed audit row must not turn it into an error.
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="hub.rollback",
                resource_type="device",
                resource_id=device.id,
                metadata={
                    "app": app.slug,
                    "from": (self._artifact_of(deployment) or Artifact()).hub_version,
                    "to": version,
                },
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            logger.exception("audit write for hub.rollback failed")
        return HubRollbackResponse(
            app=app.slug, device_id=device.id, version=version, deployment_id=result.deployments[0].id
        )

    def uninstall(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        slug: str,
        delete_data: bool,
    ) -> HubUninstallResponse:
        """Remove the app, and the broker and bridge when no other hub app on the device needs them."""
        membership = self._membership(actor, organization_id, "hub.install")
        app = self._app(slug)
        if app.hidden:
            raise ValidationAppError("hub_app_not_installable", f"{app.title} goes when the apps that need it go.")
        device = self._device(membership, device_id)
        # An install on the device waits, so it does not count on a broker that goes now.
        self._lock_device(device)
        current = self._installed(device, app)
        if current is None:
            raise NotFoundError("hub_app_not_installed", f"{device.name} does not run {app.title}.")
        apps = self.hub.apps
        still_needed: set[str] = set()
        for other in self._hub_apps_on(device):
            slug = other.hub_app or ""
            # The broker and bridge need nothing by themselves, but one that is being installed is for an app to come.
            helper = slug in apps and apps[slug].hidden
            if slug != app.slug and (not helper or self._being_installed(device, apps[slug])):
                still_needed |= set(self._requires(other))
        helpers = [apps[slug] for slug in reversed(self._requires(current)) if slug in apps]
        targets: list[tuple[HubApp, uuid.UUID]] = []
        for item in [app, *helpers]:
            if item is not app and (item.slug in still_needed or self._installed(device, item) is None):
                continue
            row = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=item.project_name)
            assert row is not None and row.desired_deployment_id is not None
            targets.append((item, row.desired_deployment_id))
        if KIND_WORKLOAD_UNINSTALL not in (advertised_actions(device) or []):
            raise ValidationAppError(
                "agent_update_needed", f"The meteorcli on {device.name} cannot uninstall software. Update it first."
            )
        # All or nothing: a Deploy still running would refuse its uninstall after the others went.
        # Locked before any device row, in one order, as a single uninstall does.
        locked = {
            deployment_id: self.deployments._lock_deployment(deployment_id)
            for deployment_id in sorted(deployment_id for _, deployment_id in targets)
        }
        for item, deployment_id in targets:
            deployment = locked[deployment_id]
            if deployment is not None and deployment.status in {"in_progress", "paused"}:
                raise ConflictError(
                    "hub_install_in_progress",
                    f"{item.title} is still being installed on {device.name}. Wait for it to finish, or cancel "
                    "its deployment, then uninstall.",
                )
        removed: list[str] = []
        try:
            for item, deployment_id in targets:
                self.deployments.uninstall_deployment(
                    actor=actor,
                    organization_id=organization_id,
                    deployment_id=deployment_id,
                    delete_data=delete_data,
                    device_ids=[device.id],
                    commit=False,
                )
                removed.append(item.slug)
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="hub.uninstall",
                resource_type="device",
                resource_id=device.id,
                metadata={"app": app.slug, "removed": removed, "delete_data": delete_data},
            )
            self.session.commit()
        except Exception:
            # One commit for all: the broker and bridge never stay behind without the app.
            self.session.rollback()
            raise
        DeviceActionService(self.session)._wake(device.id)
        return HubUninstallResponse(app=app.slug, device_id=device.id, removed=removed)

    def _install(
        self,
        actor: User,
        membership: OrganizationMembership,
        app: HubApp,
        device: Device,
        values: dict[str, Any],
        *,
        action: str,
        web: bool | None = None,
        web_hostname: str | None = None,
        web_name: str | None = None,
    ) -> HubInstallResponse:
        organization_id = membership.organization_id
        self._hold_published(device, app)
        had_address = self._current_endpoint(device, app) is not None
        endpoint = self._web_endpoint(membership, app, device, web, web_hostname, web_name)
        self.authz.require(membership, "deployment.create", device_group_id=device.device_group_id)
        reason = self._unfit_reason(app, device)
        if reason is not None:
            raise ValidationAppError("hub_device_unfit", reason)
        self._one_at_a_time(device, app)
        before = self._desired_deployment(device, app)
        values = self._keep_passwords(app, device, values)

        apps = self.hub.apps
        passwords = self._local_passwords(organization_id)
        platform = platform_values(apps, passwords)
        order = _install_order(apps, app.slug)
        # Render everything before anything is stored: a bad form value refuses the whole install.
        # A Deploy refused later (a port taken) leaves the earlier steps ordered; they are harmless alone.
        rendered: list[tuple[HubApp, RenderedStack]] = []
        for item in order:
            try:
                stack = render(
                    item,
                    values if item is app else {},
                    platform=platform,
                    platform_image=self._platform_image,
                    registry_host=self.settings.registry_public_host,
                    local_bus_password=passwords[item.local_bus.user] if item.local_bus else None,
                    variant=self._variant(item, device),
                    application=BRIDGE_APPLICATION if item.stack.meteorcloud else None,
                    folder=self.hub.folder(item.slug),
                )
            except FormError as exc:
                raise ValidationAppError("hub_form_invalid", str(exc)) from exc
            rendered.append((item, stack))
        for item, stack in rendered:
            self._check_workload_free(device, item)
            needs = stack_host_needs(stack.spec)
            if needs:
                # A USB stick: the device type must allow it, checked before anything is ordered.
                mismatch = self.deployments._host_access_mismatch(device, needs)
                if mismatch is not None:
                    raise ValidationAppError("hub_host_access", mismatch)

        if any(item.stack.meteorcloud for item in order):
            self._ensure_bridge_application(actor, organization_id)
        # Store every stack before the first Deploy: a storage failure then orders nothing.
        # One install at a time per organization from here to the first Deploy: the same stack is stored once.
        self.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"hub-artifacts:{organization_id}", 0)))
        )
        uploaded: list[str] = []
        try:
            artifacts = [
                self._artifact(actor, organization_id, item, stack, uploaded)
                for item, stack in rendered
            ]
        except Exception:
            self._discard(uploaded)
            raise
        warnings = [warning for _, stack in rendered for warning in stack.warnings]
        steps: list[HubInstallStep] = []
        for (item, stack), artifact in zip(rendered, artifacts, strict=True):
            # Each Deploy below commits, which lets go of the device: an uninstall may have come between.
            self._lock_device(device)
            if item is app:
                self._hold_published(device, app)
                there = {other.hub_app for other in self._hub_apps_on(device)}
                if self._desired_deployment(device, app) != before or any(
                    helper.slug not in there for helper in order[:-1]
                ):
                    raise ConflictError(
                        "hub_install_in_progress",
                        f"The apps on {device.name} changed while {app.title} was being installed. Try again.",
                    )
                if endpoint is not None and not (web or web_hostname or web_name):
                    # Not asked for: an address someone turned off or deleted in the meantime stays so.
                    current = self._current_endpoint(device, app)
                    if current is not None:
                        self.session.refresh(current)
                    if had_address if current is None else not current.enabled:
                        endpoint = None
            if item is not app and self._runs(device, item, artifact):
                # The broker and the bridge stay as they are when they run this version, healthy.
                steps.append(
                    HubInstallStep(app=item.slug, version=item.version, status="installed", artifact_id=artifact.id)
                )
                continue
            # The app itself is always deployed: installing again repairs it or changes its passwords.
            deployment = self.deployments.create_deployment(
                actor=actor,
                organization_id=organization_id,
                payload=DeploymentCreate(
                    artifact_id=artifact.id,
                    target=DeployTarget(device_ids=[device.id]),
                    name=f"MeteorHub: {item.title} on {device.name}"[:255],
                    force=item is app,
                    endpoint=endpoint if item is app else None,
                    # Only the bridge sends to the data API; the other apps get no SDK token.
                    overrides={} if item.stack.meteorcloud else {"meteorcloud": None},
                ),
                secret_values=stack.secrets,
            )
            steps.append(
                HubInstallStep(
                    app=item.slug,
                    version=item.version,
                    status="installing",
                    artifact_id=artifact.id,
                    deployment=deployment,
                )
            )
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action=action,
            resource_type="device",
            resource_id=device.id,
            metadata={
                "app": app.slug,
                "version": app.version,
                "steps": [{"app": step.app, "status": step.status} for step in steps],
                # Names only: a form value can be a password.
                "fields": sorted(values),
            },
        )
        self.session.commit()
        url = None
        if self.authz.check(membership, "endpoint.read", device_group_id=device.device_group_id):
            url = self._url(device, app)
        return HubInstallResponse(app=app.slug, device_id=device.id, steps=steps, url=url, warnings=warnings)

    def list_installed(
        self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID | None = None
    ) -> list[HubInstalledApp]:
        membership = self._membership(actor, organization_id, "hub.read")
        apps = self.hub.apps
        cutoff = offline_cutoff(offline_threshold_seconds=self.settings.device_offline_threshold_seconds)
        statement = (
            select(DeviceSoftware, Deployment, Artifact, Device)
            .join(Deployment, Deployment.id == DeviceSoftware.desired_deployment_id)
            .join(Artifact, Artifact.id == Deployment.artifact_id)
            .join(Device, Device.id == DeviceSoftware.device_id)
            .where(DeviceSoftware.organization_id == organization_id, Artifact.hub_app.isnot(None))
            .order_by(Device.name, Artifact.hub_app)
        )
        if device_id is not None:
            statement = statement.where(DeviceSoftware.device_id == device_id)
        addresses = {
            (endpoint.device_id, endpoint.workload_key): endpoint.hostname
            for endpoint in self.session.scalars(
                select(ApplicationEndpoint)
                .where(
                    ApplicationEndpoint.organization_id == organization_id,
                    ApplicationEndpoint.enabled.is_(True),
                    ApplicationEndpoint.workload_key.like("hub-%"),
                )
                .order_by(ApplicationEndpoint.hostname.desc())
            )
        }
        out = []
        for row, deployment, artifact, device in self.session.execute(statement).all():
            if row.sync_status == SoftwareSyncStatus.CANCELLED.value:
                continue
            if not self.authz.allows_device_group(membership, device.device_group_id):
                continue
            app = apps.get(artifact.hub_app or "")
            address = addresses.get((device.id, row.workload_key))
            running = None
            went_back = row.sync_status in {SoftwareSyncStatus.FAILED.value, SoftwareSyncStatus.ROLLED_BACK.value}
            # Only what the device said it put back: after another failure it may run neither.
            restored = row.sync_status == SoftwareSyncStatus.ROLLED_BACK.value
            if restored and row.installed_deployment_id not in (None, deployment.id):
                installed = self._artifact_of(self.session.get(Deployment, row.installed_deployment_id))
                if installed is not None and installed.hub_app == artifact.hub_app:
                    running = installed.hub_version
            previous = self._previous(deployment, device.id)
            if address and not self.authz.check(membership, "endpoint.read", device_group_id=device.device_group_id):
                address = None
            out.append(
                HubInstalledApp(
                    app=artifact.hub_app or "",
                    title=app.title if app is not None else artifact.hub_app or "",
                    version=artifact.hub_version or "",
                    latest_version=_latest(app, artifact.hub_version or ""),
                    device_id=device.id,
                    device_name=device.name,
                    workload_key=row.workload_key,
                    deployment_id=deployment.id,
                    sync_status=row.sync_status,
                    phase=row.phase,
                    health=row.health,
                    ordered_at=deployment.created_at,
                    stopped_by_user=row.stopped_by_user,
                    device_online=device.last_seen_at is not None and device.last_seen_at >= cutoff,
                    variant=(artifact.metadata_ or {}).get("hub_variant"),
                    url=f"https://{address}" if address else None,
                    certificate_status=(
                        certificate_status(self.session, self.settings, address) if address else None
                    ),
                    running_version=running if running != artifact.hub_version else None,
                    last_error=row.last_error if went_back else None,
                    previous_version=previous.hub_version if previous is not None else None,
                )
            )
        return out

    # ------------------------------------------------------------------ helpers
    def _membership(self, actor: User, organization_id: uuid.UUID, permission: str) -> OrganizationMembership:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, permission)
        return membership

    def _app(self, slug: str) -> HubApp:
        entry = self.hub.entries.get(slug)
        app = entry.app if entry is not None else None
        if app is None:
            raise NotFoundError("hub_app_not_found", "MeteorHub has no such app.")
        return app

    def _device(self, membership: OrganizationMembership, device_id: uuid.UUID) -> Device:
        device = self.deployments.devices.get(organization_id=membership.organization_id, device_id=device_id)
        if device is None or not self.authz.allows_device_group(membership, device.device_group_id):
            raise NotFoundError("device_not_found", "Device was not found.")
        return device

    def _own_registry(self, service: HubAppService) -> bool:
        image = self._platform_image(service.image) if service.platform_image else service.image
        return bool(self.settings.registry_public_host) and image.startswith(f"{self.settings.registry_public_host}/")

    def _platform_image(self, name: str) -> str:
        """The release's image, or the one built on this server for the version it ships. With its
        digest when it is in this installation's registry; empty when it is not there."""
        settings = self.settings
        if settings.hub_platform_image_tag:
            image = f"{settings.hub_platform_image_prefix}{name}:{settings.hub_platform_image_tag}"
        else:
            image = f"{settings.registry_public_host}/{HUB_NAMESPACE}/{name}:{_platform_image_versions()[name]}"
        own = f"{settings.registry_public_host}/"
        if settings.hub_platform_image_tag and not (settings.registry_public_host and image.startswith(own)):
            return image
        prefix = f"{own}{HUB_NAMESPACE}/"
        if not image.startswith(prefix):
            return ""  # an organization's part of this registry: other organizations' devices can't pull from it
        if name not in self._own_images:
            repository, _, tag = image.removeprefix(prefix).partition(":")
            try:
                digest = hub_image_digest(self.session, settings, repository, tag)
            except RegistryUnavailableError as exc:
                raise AppError("registry_unavailable", str(exc), status_code=503) from exc
            self._own_images[name] = f"{image}@{digest}" if digest else ""
        return self._own_images[name]

    def _current_endpoint(self, device: Device, app: HubApp) -> ApplicationEndpoint | None:
        return self.deployments._current_endpoint(
            organization_id=device.organization_id, device_id=device.id, workload_key=app.project_name
        )

    def _web_endpoint(
        self,
        membership: OrganizationMembership,
        app: HubApp,
        device: Device,
        web: bool | None,
        hostname: str | None,
        name: str | None = None,
    ) -> EndpointSpec | None:
        """The web address to set with the app's Deploy, checked before anything is ordered.

        Asked for (``web``), else kept when the app has an enabled one, else the app's default. A
        turned-off address stays off unless asked for. Without the endpoint permission an address
        that was not asked for is skipped, and one that was asked for is refused.
        """
        if app.web is None:
            return None
        current = self._current_endpoint(device, app)
        live = current is not None and current.enabled
        asked = web is True or bool(hostname) or bool(name)
        if web is None:
            # The default is for a first install: an installed app without an address had it removed or declined.
            first = current is None and self._installed(device, app) is None
            web = live or bool(hostname) or bool(name) or (first and not app.web.default_off)
        if not web:
            return None
        permission = "endpoint.update" if current is not None else "endpoint.create"
        if not self.authz.check(membership, permission, device_group_id=device.device_group_id):
            if asked:
                self.authz.require(membership, permission, device_group_id=device.device_group_id)
            return None
        from app.endpoints.repository import EndpointRepository
        from app.endpoints.service import EndpointService
        from app.endpoints.validation import HostnameRejected, normalize_hostname

        endpoints = EndpointService(self.session)
        if name:
            # Only the name: <name>-<public ID>.<domain>, the current address when it already is
            # that, else with a number added while it is taken (an install on many devices).
            hostname = endpoints.name_hostname(device=device, name=name, current=current)
            if not hostname:
                raise ValidationAppError(
                    "invalid_hostname", f"No free address starts with {name}; choose another name."
                )
        elif hostname and (current is None or normalize_hostname(hostname) != current.hostname):
            try:
                hostname = endpoints.validate_device_hostname(hostname, device=device)
            except HostnameRejected as exc:
                raise ValidationAppError("invalid_hostname", exc.message) from exc
            taken = EndpointRepository(self.session).get_by_hostname(hostname)
            if taken is not None and (current is None or taken.id != current.id):
                raise ConflictError("hostname_taken", f"{hostname} is already in use. Choose another address.")
        elif current is None:
            # <slug>-<public ID>, e.g. node-red-k7m2x (the Deploy would name it after hub-<slug>).
            hostname = endpoints.free_suggestion(device=device, app=app.slug)
            if not hostname:
                raise ValidationAppError("invalid_hostname", "No free address is left; choose a name.")
        # No name: the Deploy keeps the current address (and its protocol).
        return EndpointSpec(
            hostname=hostname or None,
            port=app.web.port,
            protocol=current.protocol if current is not None else "http",
        )

    def _url(self, device: Device, app: HubApp) -> str | None:
        current = self._current_endpoint(device, app) if app.web is not None else None
        return f"https://{current.hostname}" if current is not None and current.enabled else None

    def _requires(self, artifact: Artifact) -> list[str]:
        """The apps an installed app needs, in install order: as recorded with it, else as the catalog
        says now, else (gone from the catalog) every helper app."""
        recorded = (artifact.metadata_ or {}).get("hub_requires")
        if recorded is not None:
            return recorded
        apps = self.hub.apps
        if artifact.hub_app in apps:
            return [item.slug for item in _install_order(apps, artifact.hub_app)[:-1]]
        return [item.slug for item in apps.values() if item.hidden]

    def _hub_apps_on(self, device: Device) -> list[Artifact]:
        """The stack of every hub app the device should run now, in the catalog or not."""
        return list(
            self.session.scalars(
                select(Artifact)
                .join(Deployment, Deployment.artifact_id == Artifact.id)
                .join(DeviceSoftware, DeviceSoftware.desired_deployment_id == Deployment.id)
                .where(
                    DeviceSoftware.device_id == device.id,
                    DeviceSoftware.sync_status != SoftwareSyncStatus.CANCELLED.value,
                    Artifact.hub_app.isnot(None),
                )
            )
        )

    def _lock_device(self, device: Device) -> None:
        """One install, rollback or uninstall of hub apps on a device at a time, until the next commit."""
        key = f"hub-install:{device.id}"
        self.session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))

    def _hold_published(self, device: Device, app: HubApp) -> None:
        """Keep a published app in the catalog until the next commit: a platform admin's unlist or
        remove waits, and a remove then sees this device."""
        if not self.hub.entries[app.slug].published:
            return
        listed = self.session.scalar(
            select(HubPublishedApp.listed).where(HubPublishedApp.slug == app.slug).with_for_update(read=True)
        )
        if listed is None:
            raise NotFoundError("hub_app_not_found", "MeteorHub has no such app.")
        if not listed and self._installed(device, app) is None:
            # Unlisted by a platform admin: devices that run it keep it (settings, updates), no new ones.
            raise ValidationAppError("hub_app_unlisted", f"{app.title} is no longer offered for new installs.")

    def _lock(self, device: Device, app: HubApp) -> DeviceSoftware | None:
        """Hold the device until this request commits, and read the app's desired state fresh."""
        self._lock_device(device)
        return self.deployments.software_rows.get_by_workload(
            device_id=device.id, workload_key=app.project_name, for_update=True
        )

    def _one_at_a_time(self, device: Device, app: HubApp) -> None:
        """One install of an app on a device at a time: a second click waits for the first, then is refused.

        A transaction lock on the device holds until this request commits, so two installs sent
        together run one after the other, and the second reads what the first committed. Only this
        device's own progress counts, not other devices of the same Deploy.
        """
        row = self._lock(device, app)
        if row is None or row.desired_deployment_id is None:
            return
        on_device = self.session.scalar(
            select(DeploymentDevice.status).where(
                DeploymentDevice.deployment_id == row.desired_deployment_id,
                DeploymentDevice.device_id == device.id,
            )
        )
        deployment = self.session.get(Deployment, row.desired_deployment_id)
        running = deployment is not None and deployment.status in {"in_progress", "paused"}
        if running and on_device in {"pending", "queued", "updating"}:
            raise ConflictError(
                "hub_install_in_progress",
                f"{app.title} is already being installed on {device.name}. Wait for it to finish, or cancel its "
                "deployment, then install again.",
            )

    def _artifact_of(self, deployment: Deployment | None) -> Artifact | None:
        return self.session.get(Artifact, deployment.artifact_id) if deployment is not None else None

    def _previous(self, deployment: Deployment, device_id: uuid.UUID) -> Artifact | None:
        """The hub artifact a rollback of ``deployment`` would put back on the device, or None."""
        if deployment.uninstalled_at is not None:
            return None
        row = self.session.scalar(
            select(DeploymentDevice).where(
                DeploymentDevice.deployment_id == deployment.id, DeploymentDevice.device_id == device_id
            )
        )
        if row is None or row.activated_at is None:
            return None
        target = self.deployments._rollback_target(deployment, row)
        artifact = self._artifact_of(self.session.get(Deployment, target)) if target is not None else None
        current = self._artifact_of(deployment)
        if artifact is None or current is None or artifact.hub_app != current.hub_app:
            return None
        return artifact

    def _being_installed(self, device: Device, app: HubApp) -> bool:
        desired = self._desired_deployment(device, app)
        deployment = self.session.get(Deployment, desired) if desired is not None else None
        return deployment is not None and deployment.status in {"in_progress", "paused"}

    def _desired_deployment(self, device: Device, app: HubApp) -> uuid.UUID | None:
        """Read as a column: the session keeps the rows it loaded before another request committed."""
        return self.session.scalar(
            select(DeviceSoftware.desired_deployment_id).where(
                DeviceSoftware.device_id == device.id, DeviceSoftware.workload_key == app.project_name
            )
        )

    def _installed(self, device: Device, app: HubApp) -> Artifact | None:
        """The hub artifact of ``app`` the device should run now, if any."""
        row = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=app.project_name)
        if row is None or row.desired_deployment_id is None or row.sync_status == SoftwareSyncStatus.CANCELLED.value:
            return None
        deployment = self.session.get(Deployment, row.desired_deployment_id)
        artifact = self.session.get(Artifact, deployment.artifact_id) if deployment is not None else None
        return artifact if artifact is not None and artifact.hub_app == app.slug else None

    def _runs(self, device: Device, app: HubApp, artifact: Artifact) -> bool:
        """Whether the device runs this exact stack, or is installing it now, and it is not broken."""
        current = self._installed(device, app)
        if current is None or current.id != artifact.id:
            return False
        row = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=app.project_name)
        if row is None:
            return False
        if row.sync_status in {SoftwareSyncStatus.PENDING.value, SoftwareSyncStatus.UPDATING.value}:
            return True
        return row.sync_status == SoftwareSyncStatus.IN_SYNC.value and row.health != SoftwareHealth.UNHEALTHY.value

    def _check_workload_free(self, device: Device, app: HubApp) -> None:
        row = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=app.project_name)
        if row is None or row.desired_deployment_id is None or row.sync_status == SoftwareSyncStatus.CANCELLED.value:
            return
        if self._installed(device, app) is None:
            raise ConflictError(
                "hub_name_taken",
                f"{device.name} already runs other software named {app.project_name}. Remove it first.",
            )

    def _local_passwords(self, organization_id: uuid.UUID) -> dict[str, str]:
        """Every catalog login on the local broker, made the first time it is needed."""
        users = sorted(local_bus_users(self.hub.apps))
        for user in users:
            password = secrets.token_urlsafe(24)
            self.session.execute(
                insert(HubLocalLogin)
                .values(
                    id=uuid.uuid4(),
                    organization_id=organization_id,
                    username=user,
                    sealed_password=seal(self.settings, password, context=self._login_context(organization_id, user)),
                )
                .on_conflict_do_nothing(constraint="uq_hub_local_logins_org_username")
            )
        rows = self.session.scalars(
            select(HubLocalLogin).where(
                HubLocalLogin.organization_id == organization_id, HubLocalLogin.username.in_(users)
            )
        ).all()
        return {
            row.username: unseal(
                self.settings, row.sealed_password, context=self._login_context(organization_id, row.username)
            )
            for row in rows
        }

    @staticmethod
    def _login_context(organization_id: uuid.UUID, user: str) -> str:
        return f"hub-local-login:{organization_id}:{user}"

    def _ensure_bridge_application(self, actor: User, organization_id: uuid.UUID) -> None:
        inserted = self.session.execute(
            insert(Application)
            .values(
                id=uuid.uuid4(),
                organization_id=organization_id,
                slug=BRIDGE_APPLICATION,
                name="MeteorHub Bridge",
                description="Sends the data of MeteorHub apps on devices (things.* streams). Made by MeteorHub.",
                permissions=BRIDGE_PERMISSIONS,
                created_by_user_id=actor.id,
            )
            .on_conflict_do_nothing(constraint="uq_applications_org_slug")
            .returning(Application.id)
        ).scalar()
        if inserted is not None:
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="application.create",
                resource_type="application",
                resource_id=inserted,
                metadata={"slug": BRIDGE_APPLICATION, "via": "hub"},
            )

    def _keep_passwords(self, app: HubApp, device: Device, values: dict[str, Any]) -> dict[str, Any]:
        """A password left empty keeps the value the device has now (settings change, update)."""
        empty = [f for f in app.form if f.type == "password" and values.get(f.name) in (None, "")]
        if not empty or self._installed(device, app) is None:
            return values
        row = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=app.project_name)
        assert row is not None and row.desired_deployment_id is not None
        current = DeploymentSecrets(self.session, self.settings).values(row.desired_deployment_id)
        kept = {f.name: current[f.name.upper()] for f in empty if current.get(f.name.upper())}
        return {**values, **kept}

    def _discard(self, keys: list[str]) -> None:
        """Delete objects stored for an install that is rolled back."""
        for key in keys:
            try:
                self.storage.delete(key)
            except Exception:
                logger.warning("Could not delete a MeteorHub stack; it is orphaned", extra={"storage_key": key})

    def _artifact(
        self,
        actor: User,
        organization_id: uuid.UUID,
        app: HubApp,
        stack: RenderedStack,
        uploaded: list[str],
    ) -> Artifact:
        """The hub artifact of this exact rendered stack: the stored one, or a new one.

        The key of a newly stored object is added to ``uploaded``.
        """
        if stack.files:
            data = build_bundle(stack.compose, stack.files)
            file_name, content_type = BUNDLE_FILE_NAME, BUNDLE_CONTENT_TYPE
        else:
            data, file_name, content_type = stack.compose.encode(), COMPOSE_FILE_NAME, COMPOSE_CONTENT_TYPE
        checksum = hashlib.sha256(data).hexdigest()
        spec = validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, stack.spec) or stack.spec
        name = app.project_name
        # The Compose file names this installation's own images by tag only: their digests count too.
        pins = "\n".join(stack.spec.get("registry_images") or [])
        version = f"{app.version}+{hashlib.sha256(data + pins.encode()).hexdigest()[:10] if pins else checksum[:10]}"
        existing = self.session.scalar(
            select(Artifact).where(
                Artifact.organization_id == organization_id,
                Artifact.hub_app == app.slug,
                Artifact.version == version,
                Artifact.checksum_sha256 == checksum,
            )
        )
        kept = {
            # The install form without passwords: what settings and updates start from.
            **({} if app.hidden else {"hub_values": stack.form_values}),
            # What an uninstall may take along, whatever a later version of the app needs.
            "hub_requires": [item.slug for item in _install_order(self.hub.apps, app.slug)[:-1]],
        }
        if existing is not None:
            existing.metadata_ = {**(existing.metadata_ or {}), **kept}
            return existing
        artifact_id = uuid.uuid4()
        key = build_storage_key(organization_id, artifact_id, file_name)
        try:
            self.storage.put(key, io.BytesIO(data), content_type=content_type)
        except Exception as exc:
            logger.exception("MeteorHub stack upload to object storage failed", extra={"storage_key": key})
            raise AppError(
                "storage_unavailable", "The app could not be stored. Please try again later.", status_code=503
            ) from exc
        uploaded.append(key)
        artifact = Artifact(
            id=artifact_id,
            organization_id=organization_id,
            device_types=[],
            name=name,
            version=version,
            kind=ArtifactKind.DOCKER_COMPOSE,
            source=ArtifactSource.FILE,
            spec=spec,
            description=f"MeteorHub: {app.title} {app.version}",
            file_name=file_name,
            content_type=content_type,
            storage_key=key,
            size_bytes=len(data),
            checksum_sha256=checksum,
            platforms=[],
            metadata_={
                "stack": True,
                **({"bundle": True} if stack.files else {}),
                **({"hub_variant": stack.variant} if stack.variant else {}),
                **kept,
            },
            hub_app=app.slug,
            hub_version=app.version,
            created_by_user_id=actor.id,
        )
        self.session.add(artifact)
        self.session.flush()
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="artifact.create",
            resource_type="artifact",
            resource_id=artifact.id,
            metadata={"name": name, "version": version, "hub_app": app.slug},
        )
        return artifact
