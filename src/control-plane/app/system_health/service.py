"""Check every service at once and say which ones work."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from app.ports.service_health import Probe, ServiceNotReadyError
from app.system_health.catalog import SERVICES, Service

logger = logging.getLogger(__name__)

ServiceStatus = Literal["working", "problem", "down", "off"]

# All probes together; one that takes longer counts as not answering.
DEADLINE_SECONDS = 5.0
# Everyone looking at the page shares one round of checks.
CACHE_SECONDS = 10.0


class ServiceHealth(BaseModel):
    key: str
    name: str
    technical_name: str
    description: str
    impact: str
    # problem: it runs but says it cannot do its work. off: not switched on for this installation.
    status: ServiceStatus


class SystemHealthResponse(BaseModel):
    checked_at: datetime
    services: list[ServiceHealth]


def _run(service: Service, probe: Probe) -> ServiceStatus:
    try:
        probe()
    except ServiceNotReadyError as exc:
        # The reason can name internal hosts, so it goes to the log and not to the page.
        logger.warning("Service %s is not ready: %s", service.key, exc)
        return "problem"
    except Exception as exc:
        logger.warning("Service %s does not answer: %s: %s", service.key, type(exc).__name__, exc)
        return "down"
    return "working"


def check_services(
    probes: dict[str, Probe], *, profiles: frozenset[str], deadline: float = DEADLINE_SECONDS
) -> SystemHealthResponse:
    """``profiles`` are the Compose profiles in use; empty when unknown (Kubernetes)."""
    pool = ThreadPoolExecutor(max_workers=max(1, len(probes)), thread_name_prefix="system-health")
    futures = {
        service.key: pool.submit(_run, service, probes[service.key]) for service in SERVICES if service.key in probes
    }
    wait(futures.values(), timeout=deadline)
    pool.shutdown(wait=False, cancel_futures=True)

    services = []
    for service in SERVICES:
        future = futures.get(service.key)
        if future is None and service.hide_unused:
            continue
        status: ServiceStatus
        if service.key == "control-plane":
            status = "working"  # it is answering this request
        elif future is None:
            status = "off"
        else:
            status = future.result() if future.done() and not future.cancelled() else "down"
            if status == "down" and service.profile and profiles and service.profile not in profiles:
                status = "off"
        services.append(
            ServiceHealth(
                key=service.key,
                name=service.name,
                technical_name=service.technical_name,
                description=service.description,
                impact=service.impact,
                status=status,
            )
        )
    return SystemHealthResponse(checked_at=datetime.now(UTC), services=services)


class SystemHealthChecker:
    def __init__(self, probes: dict[str, Probe], *, profiles: frozenset[str]) -> None:
        self._probes = probes
        self._profiles = profiles
        self._lock = threading.Lock()
        self._last: SystemHealthResponse | None = None
        self._expires = 0.0

    def check(self) -> SystemHealthResponse:
        with self._lock:
            if self._last is None or time.monotonic() >= self._expires:
                self._last = check_services(self._probes, profiles=self._profiles)
                self._expires = time.monotonic() + CACHE_SECONDS
            return self._last
