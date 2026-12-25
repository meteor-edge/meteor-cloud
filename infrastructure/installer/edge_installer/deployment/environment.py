"""Environment variable assembly for deployment."""

from __future__ import annotations

import os

from edge_installer.config.models import InstallationConfig
from edge_installer.providers.aws.outputs import TerraformOutputs


def platform_url(config: InstallationConfig, outputs: TerraformOutputs) -> str:
    if config.platform.public_url:
        return config.platform.public_url.rstrip("/")
    if config.platform.domain:
        scheme = "https" if config.network.allow_https else "http"
        return f"{scheme}://{config.platform.domain}"
    return f"http://{outputs.connect_ip}"


def build_ansible_extra_vars(
    config: InstallationConfig,
    outputs: TerraformOutputs,
) -> dict[str, str]:
    url = platform_url(config, outputs)
    enabled = config.enabled_service_names()
    extra: dict[str, str] = {
        "installation_name": config.installation.name,
        "platform_version": config.platform.version,
        "platform_domain": config.platform.domain or "",
        "platform_public_url": url,
        "enabled_services": enabled,
        "demo_data": str(config.installation.demo).lower(),
        "repository_url": config.deployment.repository_url,
        "git_ref": config.deployment.git_ref,
        "image_source": config.deployment.image_source,
        "backend_image": config.deployment.backend_image,
        "frontend_image": config.deployment.frontend_image,
        "image_pull_policy": config.deployment.image_pull_policy,
        "postgres_provider": "bundled" if config.components.postgres.enabled else "external",
        "cache_provider": "redis" if config.components.redis.enabled else "memory",
        "postgres_database": config.components.postgres.database_name,
        "postgres_username": config.components.postgres.username,
        "platform_env": config.installation.environment,
        "observability_enabled": str(config.observability.enabled).lower(),
        "observability_backend": config.observability.backend,
        "log_format": "json" if config.observability.enabled else "console",
        "observability_components": ",".join(config.observability.components.enabled_names()),
        "observability_log_retention": f"{config.observability.log_retention_hours}h",
        "observability_metrics_retention_time": f"{config.observability.metrics_retention_days}d",
        "observability_metrics_retention_size": config.observability.metrics_retention_size,
        "vpn_listen_port": str(config.services.vpn.listen_port),
        "vpn_network_cidr": config.services.vpn.network_cidr,
        "vpn_server_address": config.services.vpn.server_address,
        # Traefik DNS-01 (app certificates) calls Route53 with the instance role.
        # The client has no region unless this is set.
        "traefik_aws_region": config.aws.region if config.aws is not None else "",
        **_mqtt_extra_vars(config),
        **_registry_extra_vars(config),
        **_history_extra_vars(config),
        **_export_extra_vars(config),
    }
    # Staging / throwaway MQTT live suites register many devices from one address.
    if config.installation.environment == "staging":
        extra["registration_rate_limit_requests"] = "1000"
        extra["enrollment_request_rate_limit_requests"] = "1000"
    # Ansible derives CONNECTIVITY_PROVIDER and the device endpoint from the gateway
    # host (generating its key when none is given); extra-vars would override that.
    vpn_key = os.environ.get("EDGE_PLATFORM_VPN_SERVER_PRIVATE_KEY", "")
    if vpn_key:
        extra["vpn_server_private_key"] = vpn_key
    if outputs.vpn_gateway_private_ip:
        # The API host reaches a dedicated gateway inside the VPC.
        extra["vpn_link_endpoint"] = f"{outputs.vpn_gateway_private_ip}:{config.services.vpn.listen_port}"
    vpn_pub = os.environ.get("EDGE_PLATFORM_VPN_SERVER_PUBLIC_KEY", "").strip()
    if vpn_pub:
        extra["wireguard_server_public_key"] = vpn_pub
    connectivity_token = os.environ.get("EDGE_PLATFORM_CONNECTIVITY_INTERNAL_TOKEN", "").strip()
    if connectivity_token:
        extra["connectivity_internal_token"] = connectivity_token
    if db_url := os.environ.get("EDGE_PLATFORM_DATABASE_URL", "").strip():
        extra["external_database_url"] = db_url
    return extra


def _registry_extra_vars(config: InstallationConfig) -> dict[str, str]:
    registry = config.services.registry
    if not config.registry_enabled():
        return {"registry_enabled": "false"}
    extra = {
        "registry_enabled": "true",
        "registry_storage_prefix": registry.storage_prefix,
        "registry_org_quota_bytes": str(registry.org_quota_bytes),
    }
    host = registry.public_host.strip()
    if not host and config.platform.domain:
        host = f"registry.{config.platform.domain}"
    if host:
        extra["registry_public_host"] = host
    if registry.storage_bucket.strip():
        extra["registry_storage_bucket"] = registry.storage_bucket.strip()
    return extra


def _mqtt_extra_vars(config: InstallationConfig) -> dict[str, str]:
    mqtt = config.services.mqtt
    if not mqtt.enabled:
        return {"mqtt_enabled": "false"}
    extra = {
        "mqtt_enabled": "true",
        "mqtt_broker": mqtt.broker,
        "mqtt_broker_port": str(mqtt.broker_port),
    }
    # Bundled: the role defaults reach EMQX inside Compose and advertise the platform host.
    if mqtt.broker == "external":
        extra["mqtt_broker_host"] = mqtt.broker_host
        extra["mqtt_public_host"] = mqtt.broker_host
    return extra


def _history_extra_vars(config: InstallationConfig) -> dict[str, str]:
    """Device charts need the data API, ClickHouse, and the NATS path. That path reads MQTT."""
    if not config.services.cloud_app.enabled or not config.services.mqtt.enabled:
        return {
            "data_api_enabled": "false",
            "nats_enabled": "false",
            "dataplane_storage": "postgres",
        }
    return {
        "data_api_enabled": "true",
        "nats_enabled": "true",
        "dataplane_storage": "clickhouse",
    }


def _export_extra_vars(config: InstallationConfig) -> dict[str, str]:
    """App-data exports need the data API and ClickHouse. The worker stays off without them."""
    history = _history_extra_vars(config)
    enabled = history["data_api_enabled"] == "true" and history["dataplane_storage"] == "clickhouse"
    return {"exports_enabled": "true" if enabled else "false"}


def secret_env_vars() -> dict[str, str]:
    keys = (
        "EDGE_PLATFORM_POSTGRES_PASSWORD",
        "EDGE_PLATFORM_DATABASE_URL",
        "EDGE_PLATFORM_JWT_SECRET",
        "EDGE_PLATFORM_ADMIN_EMAIL",
        "EDGE_PLATFORM_ADMIN_PASSWORD",
        "EDGE_PLATFORM_ACME_EMAIL",
        "EDGE_PLATFORM_REDIS_PASSWORD",
        "EDGE_PLATFORM_MQTT_PLATFORM_PASSWORD",
        "EDGE_PLATFORM_MQTT_INTERNAL_TOKEN",
        "EDGE_PLATFORM_DATA_PLANE_INTERNAL_TOKEN",
        "EDGE_PLATFORM_CLICKHOUSE_PASSWORD",
        "EDGE_PLATFORM_EXPORT_WORKER_TOKEN",
        "EDGE_PLATFORM_NATS_INGEST_PASSWORD",
        "EDGE_PLATFORM_NATS_RULES_PASSWORD",
        "EDGE_PLATFORM_NATS_CHWRITER_PASSWORD",
        "EDGE_PLATFORM_NATS_ADMIN_PASSWORD",
        "EDGE_PLATFORM_NATS_DATAAPI_PASSWORD",
        "APP_SECRET_KEY",
        "EDGE_PLATFORM_ALERT_WEBHOOK_URL",
        "EDGE_PLATFORM_ALERT_HEARTBEAT_URL",
        "EDGE_PLATFORM_GRAFANA_ADMIN_PASSWORD",
    )
    return {key: value for key in keys if (value := os.environ.get(key))}
