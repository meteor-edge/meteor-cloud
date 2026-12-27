"""Port for telling platform admins about the installation's own services."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class DeliveryError(Exception):
    """The message did not arrive. The text is shown to the admin, so it holds no credentials."""


@dataclass(frozen=True, slots=True)
class ServiceMessage:
    subject: str
    text: str
    # For webhooks: what happened, for programs.
    data: dict[str, Any] = field(default_factory=dict)


class AlertDelivery(Protocol):
    def can_email(self) -> bool: ...

    def send(self, kind: str, target: dict[str, Any], message: ServiceMessage) -> str | None:
        """Raises DeliveryError when nobody got it. Returns a remark when only some did."""
        ...
