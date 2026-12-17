"""HTTPS certificates of app addresses: asked for early, checked, and asked for again when they fail.

Traefik gets the certificates. It asks for one when a route needs it, so the first app of an
organization would open with a browser warning for a minute or two, and it asks again after a failure
only when its configuration changes. This module keeps one row per wildcard certificate:

- an organization with a device on the private network gets its ``*.<org>.<domain>`` route before
  its first app (``requests``, used by the routing document);
- a background check looks at the certificate the proxy serves, so the console knows when an
  address opens without a warning;
- a certificate that does not arrive gets a higher ``attempts``, which renames its route: Traefik
  sees a change and asks again.

The state is in the database, not in memory: replicas must serve Traefik the same document, or it
would see a change on every poll and ask each time.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import socket
import ssl
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from cryptography import x509
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectivity.models import DeviceConnectivity
from app.core.config import Settings, get_settings
from app.endpoints.models import AppCertificate, ApplicationEndpoint
from app.endpoints.validation import org_certificate_domain, tls_domain
from app.tenancy.models import Organization

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 15
# A certificate that is served is looked at again this often (a rebuilt proxy may have lost it).
READY_RECHECK = timedelta(hours=1)
# Wait before asking again: 5, 10, 20 … minutes, at most 6 hours. Let's Encrypt allows 5 failures an hour.
FIRST_RETRY = timedelta(minutes=5)
MAX_RETRY = timedelta(hours=6)
CONNECT_TIMEOUT_SECONDS = 5

# Not a valid app address (an underscore), so it can never take one.
CERTIFICATE_HOST = "_certificate"

# Fixed pg advisory lock key ("certs" in ASCII): one replica checks at a time.
CHECK_LOCK_KEY = 0x6365727473


class ProxyUnreachable(Exception):
    """The proxy did not answer, which says nothing about its certificates."""


def checks_enabled(settings: Settings) -> bool:
    return bool(settings.apps_tls_check_address.strip() and settings.apps_base_domain)


def certificate_host(domain: str) -> str:
    """A name the wildcard ``domain`` covers that no app can have."""
    return f"{CERTIFICATE_HOST}.{domain.removeprefix('*.')}"


def router_name(domain: str, attempts: int) -> str:
    """Changes with ``attempts``, which makes Traefik ask for a missing certificate again."""
    return f"certificate-{hashlib.sha256(domain.encode()).hexdigest()[:16]}-{attempts}"


def retry_delay(attempts: int) -> timedelta:
    return min(FIRST_RETRY * 2 ** min(attempts, 10), MAX_RETRY)


def organization_domains(session: Session, settings: Settings) -> set[str]:
    """Wildcards of organizations that can publish an app: those with a device on the private network."""
    slugs = session.scalars(
        select(Organization.slug).where(Organization.id.in_(select(DeviceConnectivity.organization_id).distinct()))
    )
    domains = (
        org_certificate_domain(
            org_slug=slug,
            apps_base_domain=settings.apps_base_domain,
            reserved=settings.reserved_app_names,
            allow_short_names=settings.apps_allow_short_names,
        )
        for slug in slugs
    )
    return {domain for domain in domains if domain is not None}


def requests(session: Session, settings: Settings) -> list[tuple[str, int]]:
    """(wildcard, attempts) to route for its certificate alone, sorted so that the document is stable."""
    if not checks_enabled(settings):
        return []
    attempts = {
        domain: count for domain, count in session.execute(select(AppCertificate.domain, AppCertificate.attempts))
    }
    # A per-device wildcard is asked for by its app's route; it needs one of its own only to retry.
    domains = organization_domains(session, settings) | {domain for domain, count in attempts.items() if count}
    return [(domain, attempts.get(domain, 0)) for domain in sorted(domains)]


def certificate_status(session: Session, settings: Settings, hostname: str) -> str | None:
    """ready | pending | delayed (asked for more than once), or None when this install does not check."""
    if not checks_enabled(settings):
        return None
    row = session.get(AppCertificate, tls_domain(hostname, apps_base_domain=settings.apps_base_domain))
    if row is None:
        return "pending"
    if row.ready:
        return "ready"
    return "delayed" if row.attempts else "pending"


def proxy_serves_certificate(address: str, domain: str) -> bool:
    """Whether the proxy answers TLS for ``domain`` with a current certificate of that name.

    The name decides, not the issuer: without a certificate Traefik serves its own default one, and an
    install may use a private or staging CA that this host does not trust.
    """
    host, _, port = address.strip().rpartition(":")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with (
            socket.create_connection((host.strip("[]"), int(port)), timeout=CONNECT_TIMEOUT_SECONDS) as raw,
            context.wrap_socket(raw, server_hostname=certificate_host(domain)) as tls,
        ):
            der = tls.getpeercert(binary_form=True)
    except OSError as exc:
        raise ProxyUnreachable(str(exc)) from exc
    if not der:
        return False
    certificate = x509.load_der_x509_certificate(der)
    try:
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    current = certificate.not_valid_before_utc <= datetime.now(UTC) < certificate.not_valid_after_utc
    return current and domain in names.get_values_for_type(x509.DNSName)


def check_certificates(
    session: Session,
    settings: Settings,
    *,
    serves: Callable[[str, str], bool] = proxy_serves_certificate,
    now: datetime | None = None,
) -> None:
    """Bring the certificate rows up to date with the addresses in use and what the proxy serves."""
    if not checks_enabled(settings):
        return
    # Released with the transaction.
    if not session.scalar(select(func.pg_try_advisory_xact_lock(CHECK_LOCK_KEY))):
        session.rollback()
        return
    now = now or datetime.now(UTC)
    needed = organization_domains(session, settings) | {
        tls_domain(hostname, apps_base_domain=settings.apps_base_domain)
        for hostname in session.scalars(select(ApplicationEndpoint.hostname))
    }
    rows = {row.domain: row for row in session.scalars(select(AppCertificate))}
    for domain in rows.keys() - needed:
        session.delete(rows.pop(domain))
    for domain in needed - rows.keys():
        rows[domain] = AppCertificate(domain=domain, ready=False, attempts=0, next_attempt_at=now + FIRST_RETRY)
        session.add(rows[domain])

    for domain, row in sorted(rows.items()):
        if row.ready and row.checked_at is not None and now - row.checked_at < READY_RECHECK:
            continue
        try:
            ready = serves(settings.apps_tls_check_address, domain)
        except ProxyUnreachable as exc:
            logger.warning("Certificate check: no answer from %s: %s", settings.apps_tls_check_address, exc)
            break
        row.checked_at = now
        if ready:
            row.ready = True
        elif row.ready:
            logger.warning("The certificate for %s is no longer served", domain)
            row.ready, row.attempts, row.next_attempt_at = False, 0, now + FIRST_RETRY
        elif now >= row.next_attempt_at:
            row.attempts += 1
            row.next_attempt_at = now + retry_delay(row.attempts)
            logger.warning("No certificate for %s yet: asking again (attempt %d)", domain, row.attempts)
    session.commit()


def _check_with_new_session() -> None:
    from app.core.database import SessionLocal

    with SessionLocal() as session:
        check_certificates(session, get_settings())


async def run_certificate_checks() -> None:
    """Check in a worker thread; errors never stop the loop."""
    while True:
        try:
            await asyncio.to_thread(_check_with_new_session)
        except Exception:
            logger.exception("Certificate check failed")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
