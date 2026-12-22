"""Select infrastructure adapters from configuration.

Unsupported provider names fail fast. Future providers are not implemented.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.devices.rate_limit import InMemoryRateLimiter, RedisRateLimiter
from app.mqtt.service import NoopPublisher
from app.ports.cache import RateLimiter
from app.ports.connectivity import DeviceConnectivityProvider
from app.ports.deployment import DeploymentProvider
from app.ports.identity import IdentityDirectory
from app.ports.llm import ChatModel
from app.ports.mqtt import MQTTGateway
from app.ports.observability import Metrics
from app.ports.registry import ContainerRegistry
from app.ports.shell import DeviceShellProvider
from app.ports.storage import ObjectStorage

logger = logging.getLogger(__name__)


def mqtt_gateway(settings: Settings) -> MQTTGateway:
    if not settings.mqtt_enabled:
        return NoopPublisher()
    # Every broker sits behind the data plane's HTTP API, so the gateway is the same.
    # Broker-specific behaviour lives in app/adapters/mqtt_brokers.py.
    if settings.mqtt_provider not in {"mosquitto", "emqx", "vernemq"}:
        raise RuntimeError(
            f"Unsupported mqtt.provider={settings.mqtt_provider!r}; use 'mosquitto', 'emqx', or 'vernemq'"
        )
    if settings.telemetry_provider != "postgresql":
        raise RuntimeError(
            f"Unsupported telemetry.provider={settings.telemetry_provider!r}; only 'postgresql' is implemented"
        )
    from app.adapters.data_plane_mqtt import DataPlaneMQTTGateway

    return DataPlaneMQTTGateway(settings)


def container_registry(
    settings: Settings, sign: Callable[[list[dict[str, Any]]], str] | None = None
) -> ContainerRegistry | None:
    """The bundled registry, or None when it is off. ``sign`` makes access tokens for its API."""
    if settings.registry_provider == "none":
        return None
    from app.adapters.distribution_registry import DistributionRegistry

    return DistributionRegistry(settings, sign)


def metrics_backend(settings: Settings) -> Metrics:
    """Return the metrics adapter. Metrics are pull-only: no backend is ever contacted."""
    from app.adapters.noop_metrics import NoopMetrics

    if not settings.metrics_enabled:
        return NoopMetrics()
    if settings.observability_backend == "prometheus":
        from app.adapters.prometheus_metrics import PrometheusMetrics

        return PrometheusMetrics()
    logger.warning(
        "OBSERVABILITY_BACKEND=%s has no metrics adapter yet; metrics are disabled",
        settings.observability_backend,
    )
    return NoopMetrics()


def rate_limiter(
    settings: Settings, *, limit: int, window_seconds: int, prefix: str, fail_open: bool = True
) -> RateLimiter:
    if settings.cache_provider == "memory":
        return InMemoryRateLimiter(limit=limit, window_seconds=window_seconds)
    if settings.cache_provider != "redis":
        raise RuntimeError(
            f"Unsupported cache.provider={settings.cache_provider!r}; only 'redis' and 'memory' are implemented"
        )
    import redis

    return RedisRateLimiter(
        redis.Redis.from_url(settings.redis_url),
        limit=limit,
        window_seconds=window_seconds,
        prefix=prefix,
        fail_open=fail_open,
    )


def chat_model(settings: Settings, *, base_url: str, api_key: str, model: str) -> ChatModel:
    """The organization's language model (its address, key and model come from its own settings)."""
    from app.adapters.openai_compatible import OpenAICompatibleChatModel
    from app.core.guarded_http import parse_allowed_hosts

    return OpenAICompatibleChatModel(
        base_url=base_url,
        api_key=api_key,
        model=model,
        allowed_private_hosts=parse_allowed_hosts(settings.assistant_allowed_private_hosts),
    )


def deployment_provider(settings: Settings, session: Session) -> DeploymentProvider | None:
    """Return the configured deployment *execution* engine, or None when disabled.

    Releases and Deploy history/UI always stay in MeteorCloud. The provider only
    carries out (or cancels) a Deploy. OS updates also run through the native provider:
    the Mender or Kairos client on the device does the A/B swap (docs/fleet/os-updates.md).
    """
    if settings.deployment_provider == "none":
        return None
    if settings.deployment_provider == "native":
        from app.adapters.native_deployment import NativeDeploymentProvider

        return NativeDeploymentProvider(session)
    raise RuntimeError(
        f"Unsupported deployment.provider={settings.deployment_provider!r}; only 'native' and 'none' are known"
    )


def connectivity_provider(settings: Settings) -> DeviceConnectivityProvider | None:
    if settings.connectivity_provider == "none":
        return None
    if settings.connectivity_provider == "wireguard":
        from app.adapters.wireguard_connectivity import WireGuardConnectivityProvider

        return WireGuardConnectivityProvider()
    raise RuntimeError(
        f"Unsupported connectivity.provider={settings.connectivity_provider!r}; only 'wireguard' and 'none' are known"
    )


def shell_provider(settings: Settings) -> DeviceShellProvider | None:
    if settings.shell_provider == "none":
        return None
    if settings.shell_provider == "echo":
        from app.adapters.ssh_gateway import EchoShellProvider

        return EchoShellProvider()
    if settings.shell_provider == "ssh_gateway":
        from app.adapters.ssh_gateway import SshGatewayProvider

        return SshGatewayProvider(
            identity_file=settings.shell_ssh_identity_file,
            client_cidr=settings.wireguard_client_cidr,
            require_host_key=settings.shell_require_host_key,
            ca_file=settings.shell_ssh_ca_file,
            cert_ttl_seconds=settings.shell_ssh_cert_ttl_seconds,
        )
    raise RuntimeError(
        f"Unsupported shell.provider={settings.shell_provider!r}; only 'ssh_gateway', 'echo', and 'none' are known"
    )


def ota_provider(settings: Settings) -> DeploymentProvider | None:
    """Deprecated: returns None when deploys are off; otherwise requires deployment_provider(session)."""
    if settings.deployment_provider == "none":
        return None
    raise RuntimeError(
        "Use deployment_provider(settings, session) for a live DeploymentProvider; "
        f"deployment.provider={settings.deployment_provider!r}"
    )


def identity_directory(settings: Settings, session: Session) -> IdentityDirectory:
    if settings.identity_provider != "local":
        raise RuntimeError(f"Unsupported identity.provider={settings.identity_provider!r}; only 'local' is implemented")
    from app.adapters.local_identity import LocalIdentityDirectory

    return LocalIdentityDirectory(session)


def object_storage(settings: Settings) -> ObjectStorage:
    """Build the configured storage adapter (S3-compatible or local filesystem).

    Raise RuntimeError for an unsupported provider; adapter initialization errors
    propagate to the caller.
    """
    if settings.object_storage_provider == "filesystem":
        from app.adapters.filesystem_storage import FilesystemObjectStorage

        return FilesystemObjectStorage(settings)
    if settings.object_storage_provider != "s3":
        raise RuntimeError(
            f"Unsupported object_storage.provider={settings.object_storage_provider!r}; "
            "only 's3' and 'filesystem' are implemented"
        )
    from app.adapters.s3_storage import S3ObjectStorage

    return S3ObjectStorage(settings)


__all__ = [
    "InMemoryRateLimiter",
    "connectivity_provider",
    "deployment_provider",
    "identity_directory",
    "mqtt_gateway",
    "object_storage",
    "ota_provider",
    "rate_limiter",
    "shell_provider",
]
