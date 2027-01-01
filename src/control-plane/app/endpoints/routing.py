"""Traefik HTTP-provider document built from registered endpoints."""

from __future__ import annotations

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header

from app.core.config import Settings, get_settings
from app.core.exceptions import UnauthorizedError
from app.endpoints.certificates import certificate_host, router_name
from app.endpoints.dependencies import EndpointSvc
from app.endpoints.validation import tls_domain

# The service of app addresses that cannot be reached (no servers: Traefik answers 503), and the
# error page shown for them and for a device that refuses or times out.
UNAVAILABLE = "app-unavailable"
UNAVAILABLE_PAGE = "app-unavailable-page"
# The page of an app that is being installed: it says so and reloads until the app answers.
INSTALLING_PAGE = "app-installing-page"

router = APIRouter(prefix="/internal/routing", tags=["internal-routing"], include_in_schema=False)


def _require_routing_token(
    settings: Annotated[Settings, Depends(get_settings)],
    x_routing_internal_token: Annotated[str | None, Header()] = None,
) -> None:
    expected = settings.routing_internal_token or settings.connectivity_internal_token
    if not expected or not hmac.compare_digest((x_routing_internal_token or "").encode(), expected.encode()):
        raise UnauthorizedError("routing_internal_forbidden", "Invalid routing internal token.")


@router.get("/traefik")
def traefik_http_provider(
    service: EndpointSvc,
    settings: Annotated[Settings, Depends(get_settings)],
    _: Annotated[None, Depends(_require_routing_token)],
) -> dict[str, Any]:
    routers: dict[str, Any] = {}
    services: dict[str, Any] = {}
    middlewares: dict[str, Any] = {}
    use_tls = bool(settings.apps_base_domain)
    error_page = settings.routing_error_page_url.strip()
    if error_page:
        # Traefik's 502 (device refused), 503 (no upstream) or 504 (timed out) gets this page instead.
        for page, path in ((UNAVAILABLE_PAGE, "/app-unavailable.html"), (INSTALLING_PAGE, "/app-installing.html")):
            middlewares[page] = {"errors": {"status": ["502-504"], "service": UNAVAILABLE_PAGE, "query": path}}
        services[UNAVAILABLE_PAGE] = {"loadBalancer": {"servers": [{"url": error_page}]}}
    installing = service.installing()
    for endpoint, upstream in service.routes():
        name = f"app-{endpoint.id.hex}"
        router: dict[str, Any] = {
            "rule": f"Host(`{endpoint.hostname}`)",
            # Not ready, turned off, or its device is offline: no server answers 503.
            "service": name if upstream else UNAVAILABLE,
            "priority": 20,
            "entryPoints": ["websecure"] if use_tls else ["web"],
        }
        if error_page:
            router["middlewares"] = [INSTALLING_PAGE if endpoint.id in installing else UNAVAILABLE_PAGE]
        if use_tls:
            # One wildcard for all apps (*.<domain>); addresses from before public IDs have their own.
            router["tls"] = {
                "certResolver": "letsencrypt-dns",
                "domains": [{"main": tls_domain(endpoint.hostname)}],
            }
        routers[name] = router
        if upstream:
            services[name] = {"loadBalancer": {"servers": [{"url": upstream}]}}
        else:
            services[UNAVAILABLE] = {"loadBalancer": {"servers": []}}
    for domain, attempts in service.certificate_requests():
        # No app behind it: Traefik gets the certificate before an app needs it, or asks for it again.
        routers[router_name(domain, attempts)] = {
            "rule": f"Host(`{certificate_host(domain)}`)",
            "service": UNAVAILABLE,
            "priority": 20,
            "entryPoints": ["websecure"],
            "tls": {"certResolver": "letsencrypt-dns", "domains": [{"main": domain}]},
        }
        services[UNAVAILABLE] = {"loadBalancer": {"servers": []}}
    if not routers:
        # Traefik rejects empty routers/services maps and keeps serving its previous routes; {} clears them.
        return {}
    http: dict[str, Any] = {"routers": routers, "services": services}
    if middlewares:
        http["middlewares"] = middlewares
    return {"http": http}
