"""MeteorHub API bodies."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.deployments.schemas import DeploymentResponse
from app.hub.catalog import FormField, Web


class HubLicense(BaseModel):
    spdx: str
    notes: str = ""


class HubAppSummary(BaseModel):
    slug: str
    title: str
    summary: str
    categories: list[str]
    version: str
    maturity: str
    # Installed only with another app (the local broker, the bridge).
    hidden: bool
    license: HubLicense
    homepage: str
    architectures: list[str]
    # Other hub apps installed with this one, in install order.
    requires_apps: list[str]
    memory_mb: int
    disk_mb: int
    # Whether the app sends its data to MeteorCloud (through the bridge).
    sends_data: bool
    web: Web | None = None
    # data:image/svg+xml;base64,... so the console needs no second, authenticated request.
    icon: str
    # Published on this installation by a platform admin (not shipped with MeteorCloud).
    published: bool = False


class HubAppDetail(HubAppSummary):
    readme: str
    license_text: str
    form: list[FormField]
    variants: list[str]


class HubPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class HubDeviceFit(BaseModel):
    device_id: uuid.UUID
    device_name: str
    can_install: bool
    # Why not, in words; None when it can.
    reason: str | None = None
    # Which build of the app the device gets (per device type), when the app has several.
    variant: str | None = None
    # The version the device has or is still getting, when the app was installed there before.
    installed_version: str | None = None
    # The app's web address on the device was turned off, or the installed app has none: that stays so
    # unless the install asks for one.
    web_address_off: bool = False


class HubPreviewResponse(BaseModel):
    app: str
    version: str
    devices: list[HubDeviceFit]


class HubInstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: uuid.UUID
    # The install form (HubAppDetail.form): field name -> value.
    values: dict[str, Any] = Field(default_factory=dict)
    # A web address for the app's page (apps with ``web``). None: on unless the app has it off by
    # default, or as it is when the app already has one. False never removes an existing address.
    web: bool | None = None
    # The address to use, e.g. "home-k7m2x.example.com"; empty: the current one, else the suggested one.
    web_hostname: str | None = Field(default=None, max_length=255)
    # Only the name part, e.g. "home": the device's public ID and the apps domain are added
    # ("home-k7m2x.example.com"), with a number while that is taken. For installs on several devices.
    web_name: str | None = Field(default=None, max_length=50, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*$")


class HubInstallStep(BaseModel):
    app: str
    version: str
    # "installing": a Deploy was made; "installed": the device runs this exact version, or is already installing it.
    status: str
    artifact_id: uuid.UUID
    deployment: DeploymentResponse | None = None


class HubInstallResponse(BaseModel):
    app: str
    device_id: uuid.UUID
    # The required apps first (the local broker, the bridge), then the app itself.
    steps: list[HubInstallStep]
    # The app's web address, when it has one.
    url: str | None = None
    warnings: list[str] = Field(default_factory=list)


class HubInstalledApp(BaseModel):
    app: str
    title: str
    version: str
    # The newest version, installed or in the catalog; differs from version when an update is available.
    latest_version: str
    device_id: uuid.UUID
    device_name: str
    workload_key: str
    deployment_id: uuid.UUID
    sync_status: str
    # Where the install is (downloading, installing, verifying), and healthy | unhealthy | unknown.
    phase: str | None = None
    health: str
    # A user stopped it on the device page.
    stopped_by_user: bool = False
    ordered_at: datetime
    device_online: bool
    variant: str | None = None
    # The app's web address (https://...), when it has one.
    url: str | None = None
    # ready | pending | delayed: the address opens without a browser warning once it is ready. Null: not checked.
    certificate_status: str | None = None
    # The version the device runs now, when it differs from ``version`` (it went back after a
    # failed update), and the device's reason.
    running_version: str | None = None
    last_error: str | None = None
    # The earlier version that worked on this device: what Roll back installs again, or null.
    previous_version: str | None = None


class HubInstalledDetail(BaseModel):
    app: str
    version: str
    latest_version: str
    device_id: uuid.UUID
    device_name: str
    deployment_id: uuid.UUID
    sync_status: str
    # The install form as last given (no passwords): the settings form starts from it.
    values: dict[str, Any]
    # Password fields with a value on the device; left empty in a new install, they keep it.
    passwords_set: list[str]
    # The app's web address (https://...), when it has one.
    url: str | None = None


class HubUninstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Also delete the app's volumes (its data) on the device.
    delete_data: bool = False


class HubRollbackRequest(BaseModel):
    # The deployment the user saw in the list (``HubInstalledApp.deployment_id``): when the app got
    # another one since, nothing is rolled back (409 hub_app_changed).
    deployment_id: uuid.UUID | None = None


class HubRollbackResponse(BaseModel):
    app: str
    device_id: uuid.UUID
    # The version the device goes back to, with the settings and passwords it had then.
    version: str
    deployment_id: uuid.UUID


class HubUninstallResponse(BaseModel):
    app: str
    device_id: uuid.UUID
    # Apps ordered removed: the app, then the broker and bridge when nothing else needs them.
    removed: list[str]
