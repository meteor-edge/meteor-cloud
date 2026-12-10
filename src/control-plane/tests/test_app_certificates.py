"""HTTPS certificates of app addresses: early requests, checks against the proxy, and retries."""

from __future__ import annotations

import base64
import contextlib
import socket
import ssl
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.endpoints.certificates import (
    MAX_RETRY,
    ProxyUnreachable,
    check_certificates,
    proxy_serves_certificate,
    retry_delay,
)
from app.endpoints.models import AppCertificate
from app.endpoints.validation import HostnameRejected, org_certificate_domain, validate_hostname
from tests.conftest import create_org_with_owner, create_user
from tests.test_deployments import _register_device, _setup_release

DOMAIN = "meteor-edge.com"
ROUTING = {"X-Routing-Internal-Token": "test-connectivity-internal"}
WG_KEY = base64.b64encode(bytes(range(96, 128))).decode()
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def settings(client: TestClient) -> Settings:
    value = get_settings().model_copy(update={"apps_tls_check_address": "traefik:443"})
    client.app.dependency_overrides[get_settings] = lambda: value
    return value


def _connect(client: TestClient, device: dict) -> None:
    response = client.post(
        "/api/v1/agent/connectivity/wireguard",
        headers={"Authorization": f"Bearer {device['device_token']}"},
        json={"public_key": WG_KEY},
    )
    assert response.status_code == 200, response.text


def _routing(client: TestClient) -> dict:
    return client.get("/internal/routing/traefik", headers=ROUTING).json()


def _rows(session: Session) -> dict[str, AppCertificate]:
    session.expire_all()
    return {row.domain: row for row in session.scalars(select(AppCertificate))}


def test_certificate_is_requested_before_the_first_app(
    client: TestClient, db_session: Session, settings: Settings
) -> None:
    org, _headers, token, _release = _setup_release(client, db_session)
    create_org_with_owner(db_session, create_user(db_session, email="idle@example.com"), slug="no-devices")
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:20:01")
    assert _routing(client) == {}  # No private network: it cannot publish an app yet.

    _connect(client, device)
    http = _routing(client)["http"]
    (router,) = http["routers"].values()
    assert router["tls"] == {"certResolver": "letsencrypt-dns", "domains": [{"main": f"*.{org.slug}.{DOMAIN}"}]}
    assert router["rule"] == f"Host(`_certificate.{org.slug}.{DOMAIN}`)"
    assert http["services"] == {router["service"]: {"loadBalancer": {"servers": []}}}
    assert _routing(client) == {"http": http}  # Any change makes Traefik ask again.


def test_nothing_changes_when_the_install_does_not_check(client: TestClient, db_session: Session) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:20:02")
    _connect(client, device)
    assert _routing(client) == {}
    created = client.post(
        f"/api/v1/organizations/{org.id}/endpoints",
        headers=headers,
        json={"device_id": device["device_id"], "hostname": f"app-dd2002.{org.slug}.{DOMAIN}", "port": 80},
    )
    assert created.json()["certificate_status"] is None
    check_certificates(db_session, get_settings(), serves=lambda *_: pytest.fail("must not check"))
    assert _rows(db_session) == {}


def test_status_retry_and_recovery(client: TestClient, db_session: Session, settings: Settings) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:20:03")
    _connect(client, device)
    org_domain, device_domain = f"*.{org.slug}.{DOMAIN}", f"*.pi.{org.slug}.{DOMAIN}"
    base = f"/api/v1/organizations/{org.id}/endpoints"
    for hostname, port in ((f"app-dd2003.{org.slug}.{DOMAIN}", 80), (f"app.pi.{org.slug}.{DOMAIN}", 81)):
        created = client.post(
            base, headers=headers, json={"device_id": device["device_id"], "hostname": hostname, "port": port}
        )
        assert created.status_code == 201, created.text
        assert created.json()["certificate_status"] == "pending"

    def statuses() -> dict[int, str]:
        return {item["port"]: item["certificate_status"] for item in client.get(base, headers=headers).json()}

    def check(served: set[str], at: datetime) -> None:
        check_certificates(db_session, settings, serves=lambda _address, domain: domain in served, now=at)

    check({org_domain}, NOW)
    assert statuses() == {80: "ready", 81: "pending"}
    before = _routing(client)

    # Not yet time to ask again: the document must not change.
    check({org_domain}, NOW + timedelta(minutes=4))
    assert _routing(client) == before

    check({org_domain}, NOW + timedelta(minutes=5))
    assert statuses() == {80: "ready", 81: "delayed"}
    retried = _routing(client)
    added = retried["http"]["routers"].keys() - before["http"]["routers"].keys()
    assert [retried["http"]["routers"][name]["tls"]["domains"] for name in added] == [[{"main": device_domain}]]

    # The next one waits longer, and changes the document again.
    check({org_domain}, NOW + timedelta(minutes=14))
    assert _routing(client) == retried
    check({org_domain}, NOW + timedelta(minutes=15))
    assert _rows(db_session)[device_domain].attempts == 2
    assert _routing(client) != retried

    check({org_domain, device_domain}, NOW + timedelta(minutes=16))
    assert statuses() == {80: "ready", 81: "ready"}

    # A rebuilt proxy lost a certificate: noticed at the hourly look.
    check({org_domain}, NOW + timedelta(minutes=30))
    assert statuses()[81] == "ready"
    check({org_domain}, NOW + timedelta(minutes=80))
    assert statuses() == {80: "ready", 81: "pending"}


def test_unreachable_proxy_is_not_a_failed_certificate(
    client: TestClient, db_session: Session, settings: Settings
) -> None:
    org, _headers, token, _release = _setup_release(client, db_session)
    _connect(client, _register_device(client, token, name="pi", mac="aa:bb:cc:dd:20:04"))
    domain = f"*.{org.slug}.{DOMAIN}"

    def unreachable(_address: str, _domain: str) -> bool:
        raise ProxyUnreachable("refused")

    check_certificates(db_session, settings, serves=unreachable, now=NOW)
    check_certificates(db_session, settings, serves=unreachable, now=NOW + timedelta(hours=1))
    row = _rows(db_session)[domain]
    assert (row.ready, row.attempts, row.checked_at) == (False, 0, None)

    check_certificates(db_session, settings, serves=lambda *_: True, now=NOW)
    check_certificates(db_session, settings, serves=unreachable, now=NOW + timedelta(hours=2))
    assert _rows(db_session)[domain].ready is True


def test_unused_certificate_is_forgotten(client: TestClient, db_session: Session, settings: Settings) -> None:
    db_session.add(AppCertificate(domain=f"*.gone.{DOMAIN}", attempts=3, next_attempt_at=NOW))
    db_session.commit()
    check_certificates(db_session, settings, serves=lambda *_: False, now=NOW)
    assert _rows(db_session) == {}


def test_retry_delay_grows_to_a_limit() -> None:
    minutes = [retry_delay(n) / timedelta(minutes=1) for n in range(4)]
    assert minutes == [5, 10, 20, 40]
    assert retry_delay(1000) == MAX_RETRY


def test_organization_certificate_domain() -> None:
    assert org_certificate_domain(org_slug="acme", apps_base_domain=DOMAIN) == f"*.acme.{DOMAIN}"
    assert org_certificate_domain(org_slug="acme", apps_base_domain=DOMAIN, allow_short_names=True) == f"*.{DOMAIN}"
    # A reserved slug can't have names of its own, so it needs no certificate for them.
    assert org_certificate_domain(org_slug="api", apps_base_domain=DOMAIN) is None
    assert org_certificate_domain(org_slug="my", apps_base_domain=DOMAIN, reserved=frozenset({"my"})) is None
    # No name fits under it, and the row would not fit its column.
    assert org_certificate_domain(org_slug="o" * 63, apps_base_domain=f"{'x' * 187}.com") is None


def test_no_app_can_take_the_certificate_route() -> None:
    with pytest.raises(HostnameRejected):
        validate_hostname(
            f"_certificate.acme.{DOMAIN}", apps_base_domain=DOMAIN, org_slug="acme", device_name="_certificate"
        )


def _tls_server(
    tmp_path: Path, names: list[str], *, days: int = 1, starts: int = -10, host: str = "127.0.0.1"
) -> tuple[str, list[str | None]]:
    """A one-connection TLS server with a self-signed certificate; returns its address and the SNI it saw."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + timedelta(days=starts))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name) for name in names]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "server.pem"
    pem.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(pem)
    seen: list[str | None] = []
    context.sni_callback = lambda _socket, name, _context: seen.append(name)
    listener = socket.create_server((host, 0), family=socket.AF_INET6 if ":" in host else socket.AF_INET)

    def serve() -> None:
        with listener:
            connection, _ = listener.accept()
            # The client may close first.
            with contextlib.suppress(OSError), connection, context.wrap_socket(connection, server_side=True) as tls:
                tls.recv(1)

    threading.Thread(target=serve, daemon=True).start()
    shown = f"[{host}]" if ":" in host else host
    return f"{shown}:{listener.getsockname()[1]}", seen


def test_proxy_check_reads_the_served_certificate(tmp_path: Path) -> None:
    domain = f"*.acme.{DOMAIN}"
    address, seen = _tls_server(tmp_path, [domain])
    assert proxy_serves_certificate(address, domain) is True
    assert seen == [f"_certificate.acme.{DOMAIN}"]

    # Traefik's own certificate, then one that ran out and one that is not valid yet.
    address, _ = _tls_server(tmp_path, ["abc.traefik.default"])
    assert proxy_serves_certificate(address, domain) is False
    address, _ = _tls_server(tmp_path, [domain], days=-1)
    assert proxy_serves_certificate(address, domain) is False

    address, _ = _tls_server(tmp_path, [domain], days=3, starts=2)
    assert proxy_serves_certificate(address, domain) is False

    with socket.create_server(("127.0.0.1", 0)) as listener:
        closed = f"127.0.0.1:{listener.getsockname()[1]}"
    with pytest.raises(ProxyUnreachable):
        proxy_serves_certificate(closed, domain)


@pytest.mark.skipif(not socket.has_ipv6, reason="no IPv6")
def test_proxy_check_accepts_an_ipv6_address(tmp_path: Path) -> None:
    domain = f"*.acme.{DOMAIN}"
    try:
        address, _ = _tls_server(tmp_path, [domain], host="::1")
    except OSError:
        pytest.skip("no IPv6 loopback")
    assert address.startswith("[::1]:")
    assert proxy_serves_certificate(address, domain) is True
