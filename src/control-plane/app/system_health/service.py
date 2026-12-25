"""Check every service at once and say which ones work."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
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


class SystemHealthChecker:
    def __init__(
        self, probes: dict[str, Probe], *, profiles: frozenset[str] | None, deadline: float = DEADLINE_SECONDS
    ) -> None:
        """``profiles`` are the Compose profiles in use; None when it is not a Compose install."""
        self._probes = probes
        self._profiles = profiles
        self._deadline = deadline
        self._pool = ThreadPoolExecutor(max_workers=max(1, len(probes)), thread_name_prefix="system-health")
        self._running: dict[str, Future[ServiceStatus]] = {}
        # Answered at least once: started, also when with a --profile flag that this process does not know.
        self._answered: set[str] = set()
        self._lock = threading.Lock()
        self._last: SystemHealthResponse | None = None
        self._expires = 0.0

    def check(self) -> SystemHealthResponse:
        with self._lock:
            if self._last is None or time.monotonic() >= self._expires:
                self._last = self._check()
                self._expires = time.monotonic() + CACHE_SECONDS
            return self._last

    def _check(self) -> SystemHealthResponse:
        for service in SERVICES:
            running = self._running.get(service.key)
            # A probe that still hangs from last time is not started again, so they cannot pile up.
            if service.key in self._probes and (running is None or running.done()):
                self._running[service.key] = self._pool.submit(_run, service, self._probes[service.key])
        wait(self._running.values(), timeout=self._deadline)

        services = []
        for service in SERVICES:
            status = self._status(service)
            if status == "off" and service.hide_unused:
                continue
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

    def _status(self, service: Service) -> ServiceStatus:
        if service.key == "control-plane":
            return "working"  # it is answering this request
        future = self._running.get(service.key)
        if future is None:
            return "off"
        status = future.result() if future.done() else "down"
        if status != "down":
            self._answered.add(service.key)
        elif (
            service.key not in self._answered
            and service.profile is not None
            and self._profiles is not None
            and service.profile not in self._profiles
        ):
            return "off"
        return status
