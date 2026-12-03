"""Registry API schemas."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

# One path component of an OCI repository name (distribution spec).
COMPONENT = r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*"
_PREFIX_RE = re.compile(rf"{COMPONENT}(?:/{COMPONENT})*")

# An image of the organization's registry, without host and namespace: team/web:1.0 or team/web@sha256:...
REFERENCE_RE = re.compile(
    rf"(?P<repository>{COMPONENT}(?:/{COMPONENT})*)"
    r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]{0,127}))?(?:@(?P<digest>sha256:[a-f0-9]{64}))?"
)
# Long enough for a slow pull: layers are requested with access tokens obtained while it runs.
PULL_PASSWORD_SECONDS = 1800


class RegistryAccountResponse(BaseModel):
    """Who a registry token is, for `meteorcli login`."""

    host: str
    namespace: str
    token_name: str
    # stack: push, and save stack versions (`meteorcli stack push`).
    access: Literal["pull", "push", "stack"]


class RegistryInfoResponse(BaseModel):
    enabled: bool
    # Host and namespace are null while the registry is off.
    host: str | None = None
    namespace: str | None = None
    used_bytes: int = 0
    # null: unlimited
    quota_bytes: int | None = None


class RegistryTokenCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["personal", "robot"] = "personal"
    # stack: push, and save stack versions with `meteorcli stack push`.
    access: Literal["pull", "push", "stack"] = "push"
    repository_prefix: str | None = Field(default=None, max_length=200)
    expires_at: AwareDatetime | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("repository_prefix")
    @classmethod
    def _valid_prefix(cls, value: str | None) -> str | None:
        value = (value or "").strip().removesuffix("/*").strip("/")
        if not value:
            return None
        if not _PREFIX_RE.fullmatch(value):
            raise ValueError("must be a lowercase repository path such as ci or team/apps")
        return value

    @model_validator(mode="after")
    def _prefix_is_for_robots(self) -> RegistryTokenCreateRequest:
        if self.repository_prefix and self.kind != "robot":
            raise ValueError("repository_prefix is only for robot tokens")
        return self


class RegistryTokenResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    kind: str
    access: str
    token_prefix: str
    repository_prefix: str | None
    user_id: uuid.UUID | None
    created_by_user_id: uuid.UUID | None
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class RegistryTokenCreateResponse(RegistryTokenResponse):
    token: str


class RegistryAccessTokenResponse(BaseModel):
    """Answer of the Docker token endpoint; clients read either ``token`` or ``access_token``."""

    token: str
    access_token: str
    expires_in: int
    issued_at: datetime


class ImageRepositoryResponse(BaseModel):
    # Without host and namespace.
    repository: str
    tag_count: int
    pushed_at: datetime


class ImagePlatform(BaseModel):
    os: str
    architecture: str
    variant: str | None = None
    size_bytes: int


class ImageTagResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    repository: str
    tag: str
    digest: str
    media_type: str
    size_bytes: int
    platforms: list[ImagePlatform]
    pushed_at: datetime
    # Name of the registry token it was pushed with.
    pushed_by: str | None = None


class RegistryEvents(BaseModel):
    """Notification envelope of CNCF Distribution; the events are read leniently."""

    events: list[dict[str, Any]] = Field(default_factory=list, max_length=1000)


class AgentPullTokenRequest(BaseModel):
    workload_key: str = Field(min_length=1, max_length=255)


class AgentPullTokenResponse(BaseModel):
    registry: str
    username: str
    # A secret.
    password: str
    expires_at: datetime
