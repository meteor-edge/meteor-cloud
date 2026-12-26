"""Fleet request and response schemas."""

from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from app.devices.identity import normalize_allowlist
from app.devices.status import ConnectivityStatus
from app.mqtt.schemas import MqttConnectInfo
from app.tenancy.schemas import validate_slug


def _optional_ip(value: object) -> str | None:
    """Return a canonical IP, or None when the value is blank or not an address.

    A bad value must not fail the heartbeat: the rest of the report still counts.
    BeforeValidator runs before the field type is checked, so a non-string
    (for example a JSON number) is discarded here instead of raising.
    """
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        address = ipaddress.ip_address(cleaned)
    except ValueError:
        return None
    if address.is_unspecified or address.is_loopback or address.is_link_local or address.is_multicast:
        return None
    return str(address)


LocalIp = Annotated[str | None, BeforeValidator(_optional_ip)]


def strip_nul(value: Any) -> Any:
    """``value`` without NUL characters in any string or key: PostgreSQL cannot store them."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {strip_nul(key): strip_nul(item) for key, item in value.items()}
    if isinstance(value, list):
        return [strip_nul(item) for item in value]
    return value


def _inventory_text(limit: int):
    """A reported inventory string, cleaned instead of refused.

    A board can report anything (firmware placeholders, very long DMI strings, NULs). A
    heartbeat or registration must never fail on it: that would take the device offline.
    So NULs are dropped, the text is trimmed and cut to ``limit``, and blank becomes None.
    """

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace("\x00", "").strip()[:limit] or None
        return value

    return BeforeValidator(clean)


def _identity_text(limit: int):
    """A reported identifier (serial number), cleaned but never cut.

    Enrollment matches devices by serial, so two long serials cut to the same prefix must
    not look like one device: an identifier longer than ``limit`` is dropped (None).
    """

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            value = value.replace("\x00", "").strip()
            return value if value and len(value) <= limit else None
        return value

    return BeforeValidator(clean)


# Reported inventory text: cleaned and cut, never refused (agent register, enroll, heartbeat).
InventoryText = Annotated[str | None, _inventory_text(255)]
# A reported serial number: cleaned; dropped when too long, never cut (used for matching).
InventorySerial = Annotated[str | None, _identity_text(255)]
InventoryShort = Annotated[str | None, _inventory_text(64)]
InventoryVersion = Annotated[str | None, _inventory_text(32)]
# Free-form JSON from the device, stored as JSONB: NULs removed.
DeviceJson = Annotated[dict[str, Any], BeforeValidator(strip_nul)]
MacList = Annotated[list[str], BeforeValidator(strip_nul)]


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _validate_optional_slug(value: str | None) -> str | None:
    """Preserve None; otherwise trim/lowercase the slug and validate its format.

    Raise ValueError unless it contains ASCII letters/digits separated by
    single hyphens and is at most 100 characters after normalization.
    """
    if value is None:
        return None
    return validate_slug(value)


def _strip_name_value(value: str | None) -> str | None:
    """Preserve None or trim the name, raising ValueError for blank text."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Name must not be blank")
    return cleaned


# --------------------------------------------------------------------------- #
# Device types
# --------------------------------------------------------------------------- #
class _DeviceTypeFields(BaseModel):
    slug: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    manufacturer: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    architecture: str | None = Field(default=None, max_length=64)
    # Board family (GET /device-type-families); none when omitted.
    family: str | None = Field(default=None, max_length=32)
    # Short model label on the icon ("5", "CM4").
    badge: str | None = Field(default=None, max_length=6)

    @field_validator("family")
    @classmethod
    def _check_family(cls, value: str | None) -> str | None:
        from app.devices.catalog import FAMILY_KEYS

        value = _strip_optional(value)
        if value is not None and value not in FAMILY_KEYS:
            raise ValueError(f"family must be one of: {', '.join(sorted(FAMILY_KEYS))}")
        return value

    @field_validator("badge")
    @classmethod
    def _strip_badge(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        """Normalize an optional slug, raising ValueError for invalid format or length."""
        return _validate_optional_slug(value)

    @field_validator("description", "manufacturer", "model", "architecture")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        """Trim optional catalog text, returning None for missing or blank values."""
        return _strip_optional(value)


def _check_capabilities(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """``capabilities.stack`` must be valid stack host access (StackHostAccess); the rest is free-form."""
    from app.artifacts.kinds import StackHostAccess

    if value is not None and value.get("stack") is not None:
        value = {**value, "stack": StackHostAccess.model_validate(value["stack"]).model_dump()}
    return value


class DeviceTypeCreateRequest(_DeviceTypeFields):
    """``slug`` is derived from ``name`` when omitted."""

    name: str = Field(min_length=1, max_length=120)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("capabilities")
    @classmethod
    def _check_stack_access(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return _check_capabilities(value)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        """Trim the name and raise ValueError if it is blank."""
        return _strip_name_value(value)  # type: ignore[return-value]


class DeviceTypeUpdateRequest(_DeviceTypeFields):
    """Only fields present in the request are changed; text fields accept null to clear."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    capabilities: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None

    @field_validator("capabilities")
    @classmethod
    def _check_stack_access(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return _check_capabilities(value)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        """Preserve None or trim the name, raising ValueError for blank text."""
        return _strip_name_value(value)


class DeviceTypeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    slug: str
    description: str | None
    manufacturer: str | None
    model: str | None
    architecture: str | None
    family: str | None = None
    badge: str | None = None
    capabilities: dict[str, Any]
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    device_count: int = 0
    artifact_count: int = 0
    created_at: datetime
    updated_at: datetime


class DeviceTypeFamilyResponse(BaseModel):
    key: str
    label: str


# --------------------------------------------------------------------------- #
# Device groups
# --------------------------------------------------------------------------- #
class _DeviceGroupFields(BaseModel):
    slug: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=2000)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        """Normalize an optional slug, raising ValueError for invalid format or length."""
        return _validate_optional_slug(value)

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class DeviceGroupCreateRequest(_DeviceGroupFields):
    """``slug`` is derived from ``name`` when omitted."""

    name: str = Field(min_length=1, max_length=120)
    labels: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        """Trim the name and raise ValueError if it is blank."""
        return _strip_name_value(value)  # type: ignore[return-value]


class DeviceGroupUpdateRequest(_DeviceGroupFields):
    """Only fields present in the request are changed; description accepts null to clear."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    labels: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        """Preserve None or trim the name, raising ValueError for blank text."""
        return _strip_name_value(value)


class DeviceGroupResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    slug: str
    description: str | None
    labels: dict[str, Any]
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    device_count: int = 0
    created_at: datetime
    updated_at: datetime


# --------------------------------------------------------------------------- #
# Registration tokens
# --------------------------------------------------------------------------- #
class RegistrationTokenCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    device_type_id: uuid.UUID | None = None
    device_group_id: uuid.UUID | None = None
    expires_at: datetime | None = None
    max_uses: int | None = Field(default=None, ge=1)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be blank")
        return cleaned


class RegistrationTokenResponse(BaseModel):
    """Registration-token metadata. Never includes the plaintext secret."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    token_prefix: str
    device_type_id: uuid.UUID | None
    device_group_id: uuid.UUID | None
    expires_at: datetime | None
    max_uses: int | None
    use_count: int
    revoked_at: datetime | None
    created_by_user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class RegistrationTokenCreateResponse(RegistrationTokenResponse):
    """Returned only at creation time; includes the one-time plaintext token."""

    token: str


# --------------------------------------------------------------------------- #
# Devices (admin)
# --------------------------------------------------------------------------- #
class DeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    # Names the device in app addresses: <name>-<public ID>.<apps domain>.
    public_id: str
    device_type_id: uuid.UUID | None
    device_group_id: uuid.UUID | None
    is_enabled: bool
    status: ConnectivityStatus
    serial_number: str | None
    mac_addresses: list[str]
    hostname: str | None
    os_name: str | None
    os_version: str | None
    kernel_version: str | None
    architecture: str | None
    hardware_model: str | None = None
    cpu_model: str | None
    cpu_cores: int | None
    memory_mb: int | None
    local_ip: str | None = None
    # Names for the device on its local network: meteor-<public ID>.local (mDNS, from the agent)
    # and <public ID>.<LAN_DNS_ZONE> (public DNS answering with the LAN address; None when off).
    local_name: str | None = None
    lan_dns_name: str | None = None
    agent_version: str | None = None
    labels: dict[str, Any]
    metadata: dict[str, Any]
    credential_prefix: str | None
    last_seen_at: datetime | None
    registered_at: datetime | None
    reregistration_allowed_until: datetime | None = None
    created_at: datetime
    updated_at: datetime
    mqtt_configured: bool = False
    mqtt_status: str | None = None
    mqtt_status_at: datetime | None = None
    mqtt_metrics: dict[str, Any] | None = None
    mqtt_metrics_at: datetime | None = None


class DeviceUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    device_type_id: uuid.UUID | None = None
    device_group_id: uuid.UUID | None = None
    labels: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None
    # Explicit flags so the caller can clear an assignment.
    clear_device_type: bool = False
    clear_device_group: bool = False

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be blank")
        return cleaned


DeviceSortField = Literal["name", "last_seen_at", "created_at", "registered_at"]
SortOrder = Literal["asc", "desc"]


class Page[T](BaseModel):
    """Typed pagination envelope."""

    items: list[T]
    total: int
    page: int
    page_size: int


class DeviceCredentialResponse(BaseModel):
    """Returned when a device credential is rotated by an admin."""

    device_id: uuid.UUID
    token: str
    credential_prefix: str


# --------------------------------------------------------------------------- #
# Agent API (device-facing)
# --------------------------------------------------------------------------- #
class AgentRegisterRequest(BaseModel):
    token: str = Field(min_length=1)
    # The device's current credential, when it has one. Re-registering hardware that is
    # already a device needs it, unless an administrator allowed re-registration.
    device_token: str | None = Field(default=None, max_length=512)
    name: str | None = Field(default=None, max_length=255)
    serial_number: InventorySerial = None
    mac_addresses: MacList = Field(default_factory=list)
    hostname: InventoryText = None
    os_name: InventoryText = None
    os_version: InventoryText = None
    kernel_version: InventoryText = None
    architecture: InventoryShort = None
    hardware_model: InventoryText = None
    cpu_model: InventoryText = None
    cpu_cores: int | None = Field(default=None, ge=0)
    memory_mb: int | None = Field(default=None, ge=0)
    local_ip: LocalIp = Field(default=None, max_length=64)
    agent_version: InventoryVersion = None
    labels: DeviceJson = Field(default_factory=dict)
    metadata: DeviceJson = Field(default_factory=dict)


class AgentRegisterResponse(BaseModel):
    device_id: uuid.UUID
    device_token: str
    organization_id: uuid.UUID
    name: str
    heartbeat_interval_seconds: int
    mqtt: MqttConnectInfo | None = None


class AgentHeartbeatRequest(BaseModel):
    hostname: InventoryText = None
    os_name: InventoryText = None
    os_version: InventoryText = None
    kernel_version: InventoryText = None
    architecture: InventoryShort = None
    serial_number: InventorySerial = None
    mac_addresses: MacList = Field(default_factory=list)
    hardware_model: InventoryText = None
    cpu_model: InventoryText = None
    cpu_cores: int | None = Field(default=None, ge=0)
    memory_mb: int | None = Field(default=None, ge=0)
    local_ip: LocalIp = Field(default=None, max_length=64)
    agent_version: InventoryVersion = None
    metrics: DeviceJson = Field(default_factory=dict)
    # Agent-reported install capabilities (systemd, docker, docker_compose, …).
    capabilities: DeviceJson = Field(default_factory=dict)
    # Installed / sync status for known workloads; unknown keys are ignored.
    software_report: Annotated[list[dict[str, Any]], BeforeValidator(strip_nul)] = Field(default_factory=list)
    # True when the agent sent ``"local_ip": null`` (it has no LAN address now). A value that is
    # not an IP also validates to None, but that one keeps the stored address.
    _clears_local_ip: bool = PrivateAttr(default=False)

    @model_validator(mode="wrap")
    @classmethod
    def _note_cleared_local_ip(cls, data: Any, handler: Any) -> AgentHeartbeatRequest:
        model = handler(data)
        if isinstance(data, dict) and "local_ip" in data and data["local_ip"] is None:
            model._clears_local_ip = True
        return model

    @property
    def clears_local_ip(self) -> bool:
        return self._clears_local_ip


class AgentHeartbeatResponse(BaseModel):
    device_id: uuid.UUID
    status: ConnectivityStatus
    heartbeat_interval_seconds: int
    server_time: datetime
    desired_software: list[dict[str, Any]] = Field(default_factory=list)
    # Wi-Fi changes are waiting: collect them from GET /api/v1/agent/network/wifi.
    wifi_pending: bool = False
    # Restart, shut-down or SSH-user actions are waiting: collect from GET /api/v1/agent/actions.
    actions_pending: bool = False
    # Short public ID: the agent answers for meteor-<public_id>.local on the local network.
    public_id: str | None = None


# --------------------------------------------------------------------------- #
# Enrollment API keys (admin)
# --------------------------------------------------------------------------- #
AUTO_APPROVE_ALLOWLIST_MAX = 10_000


class EnrollmentAutoApproveRule(BaseModel):
    """Approve matching enrollment requests from this key without a person.

    A request matches when the rule is not past ``until``, fewer than
    ``max_devices`` requests were approved by it, and (when ``allowlist`` is not
    empty) the device's serial number or primary MAC address is on it. A rule
    needs an allow-list, a maximum, or both, so a leaked key cannot enroll an
    unlimited number of devices.
    """

    device_type_id: uuid.UUID | None = None
    device_group_id: uuid.UUID | None = None
    allowlist: list[Annotated[str, Field(max_length=255)]] = Field(
        default_factory=list, max_length=AUTO_APPROVE_ALLOWLIST_MAX
    )
    max_devices: int | None = Field(default=None, ge=1, le=1_000_000)
    until: datetime | None = None

    @field_validator("allowlist")
    @classmethod
    def _normalize_allowlist(cls, value: list[str]) -> list[str]:
        return normalize_allowlist(value)

    @model_validator(mode="after")
    def _bounded(self) -> EnrollmentAutoApproveRule:
        if not self.allowlist and self.max_devices is None:
            raise ValueError("An auto-approve rule needs an allow-list of serials/MACs, a maximum count, or both")
        return self


class EnrollmentAutoApproveRuleResponse(EnrollmentAutoApproveRule):
    approved_count: int = 0


class EnrollmentApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    expires_at: datetime | None = None
    auto_approve: EnrollmentAutoApproveRule | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be blank")
        return cleaned


class EnrollmentApiKeyResponse(BaseModel):
    """API-key metadata. Never includes the plaintext secret."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    key_prefix: str
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    created_by_user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    auto_approve_rule: EnrollmentAutoApproveRuleResponse | None = None


class EnrollmentApiKeyCreateResponse(EnrollmentApiKeyResponse):
    """Returned only at creation time; includes the one-time plaintext key."""

    api_key: str


# --------------------------------------------------------------------------- #
# Device enrollment requests (admin)
# --------------------------------------------------------------------------- #
EnrollmentStatus = Literal["pending", "approved", "rejected", "expired"]


class DeviceEnrollmentRequestResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    status: str
    claim_secret_prefix: str
    requested_name: str | None
    assigned_name: str | None
    # What the device will be called unless an administrator picks a name (list responses, unclaimed requests).
    suggested_name: str | None = None
    # Set when the suggestion is ``<kind>-<name_suffix>``: the kind follows the device type picked at approval.
    name_suffix: str | None = None
    # Catalog device type that fits the reported board model (pending requests without a type).
    suggested_device_type_id: uuid.UUID | None = None
    device_type_id: uuid.UUID | None
    device_group_id: uuid.UUID | None
    serial_number: str | None
    mac_addresses: list[str]
    hostname: str | None
    os_name: str | None
    os_version: str | None
    kernel_version: str | None
    architecture: str | None
    hardware_model: str | None = None
    cpu_model: str | None
    cpu_cores: int | None
    memory_mb: int | None
    reviewed_by_user_id: uuid.UUID | None
    reviewed_at: datetime | None
    rejection_reason: str | None
    auto_approved: bool = False
    claimed_at: datetime | None
    device_id: uuid.UUID | None
    enrollment_key_id: uuid.UUID | None = None
    enrollment_key_name: str | None = None
    enrollment_key_prefix: str | None = None
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class EnrollmentApproveRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    device_type_id: uuid.UUID | None = None
    device_group_id: uuid.UUID | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class EnrollmentRejectRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str | None) -> str | None:
        return _strip_optional(value)


BULK_REVIEW_MAX = 500


class EnrollmentBulkApproveRequest(BaseModel):
    """Approve many pending requests with one device type and group; names are generated."""

    request_ids: list[uuid.UUID] = Field(min_length=1, max_length=BULK_REVIEW_MAX)
    device_type_id: uuid.UUID | None = None
    device_group_id: uuid.UUID | None = None


class EnrollmentBulkRejectRequest(EnrollmentRejectRequest):
    request_ids: list[uuid.UUID] = Field(min_length=1, max_length=BULK_REVIEW_MAX)


class EnrollmentBulkSkipped(BaseModel):
    request_id: uuid.UUID
    reason: Literal["not_found", "not_pending"]


class EnrollmentBulkResult(BaseModel):
    updated: list[DeviceEnrollmentRequestResponse]
    skipped: list[EnrollmentBulkSkipped]


# --------------------------------------------------------------------------- #
# Agent enrollment API (device-facing, API-key authenticated)
# --------------------------------------------------------------------------- #
class AgentEnrollRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    serial_number: InventorySerial = None
    mac_addresses: MacList = Field(default_factory=list)
    hostname: InventoryText = None
    os_name: InventoryText = None
    os_version: InventoryText = None
    kernel_version: InventoryText = None
    architecture: InventoryShort = None
    hardware_model: InventoryText = None
    cpu_model: InventoryText = None
    cpu_cores: int | None = Field(default=None, ge=0)
    memory_mb: int | None = Field(default=None, ge=0)
    local_ip: LocalIp = Field(default=None, max_length=64)
    labels: DeviceJson = Field(default_factory=dict)
    metadata: DeviceJson = Field(default_factory=dict)


class AgentEnrollResponse(BaseModel):
    request_id: uuid.UUID
    claim_secret: str
    status: EnrollmentStatus
    poll_interval_seconds: int
    expires_at: datetime | None


class AgentEnrollCheckResponse(BaseModel):
    ok: bool
    organization_id: uuid.UUID
    organization_name: str
    key_name: str
    key_prefix: str
    expires_at: datetime | None


class AgentEnrollPollRequest(BaseModel):
    request_id: uuid.UUID
    claim_secret: str = Field(min_length=1)


class AgentEnrollPollResponse(BaseModel):
    status: EnrollmentStatus
    poll_interval_seconds: int
    # Present only once, when an approved request is first claimed.
    device_id: uuid.UUID | None = None
    device_token: str | None = None
    organization_id: uuid.UUID | None = None
    name: str | None = None
    heartbeat_interval_seconds: int | None = None
    mqtt: MqttConnectInfo | None = None
    rejection_reason: str | None = None
