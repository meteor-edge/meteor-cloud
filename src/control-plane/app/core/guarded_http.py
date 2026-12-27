"""HTTP requests to a URL a customer typed, made from inside the platform's network.

Connections go only to public addresses, or to hosts the operator listed. The check runs
on the address the socket connects to (not on an earlier lookup that DNS could answer
differently). Redirects are not followed and environment proxies are not used. The whole
exchange, not only each read, ends at a deadline.
"""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import re
import socket
import threading
import time
import urllib.parse
from collections.abc import Iterator

from app.core.exceptions import ValidationAppError

PRIVATE_URL_MESSAGE = (
    "The base URL points at a private address. The operator can allow its host with ASSISTANT_ALLOWED_PRIVATE_HOSTS."
)
_HOST_RE = re.compile(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*")
# Global unicast. Everything else IPv6 is local, or carries an IPv4 address (NAT64, mapped, compatible).
_IPV6_GLOBAL = ipaddress.ip_network("2000::/3")


class AddressNotAllowedError(OSError):
    """The host resolves to an address this server must not call."""


def parse_allowed_hosts(value: str) -> frozenset[str]:
    return frozenset(host.strip().lower() for host in value.split(",") if host.strip())


def url_host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def _literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def check_base_url(url: str, allowed_private_hosts: frozenset[str]) -> str:
    """The URL without a trailing slash, or a 422 that says what is wrong with it."""
    cleaned = url.strip().rstrip("/")
    try:
        parts = urllib.parse.urlsplit(cleaned)
        host, _ = (parts.hostname or "").lower(), parts.port
    except ValueError as exc:
        raise ValidationAppError("base_url_invalid", "The base URL is not a valid URL.") from exc
    literal = _literal(host)
    if (
        parts.scheme not in {"http", "https"}
        or not re.fullmatch(r"[!-~]+", cleaned)
        or (literal is None and not (len(host) <= 253 and _HOST_RE.fullmatch(host)))
    ):
        raise ValidationAppError("base_url_invalid", "The base URL must look like https://api.example.com/v1.")
    if "@" in parts.netloc or "?" in cleaned or "#" in cleaned:
        raise ValidationAppError("base_url_invalid", "The base URL cannot hold a user, password, query or fragment.")
    if host in allowed_private_hosts:
        return cleaned
    if parts.scheme != "https":
        raise ValidationAppError("base_url_invalid", "The base URL must use https.")
    # A name is checked on every connection instead.
    if literal is not None and not _is_public(literal):
        raise ValidationAppError("base_url_private", PRIVATE_URL_MESSAGE)
    return cleaned


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not address.is_global or address.is_multicast:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        return address in _IPV6_GLOBAL and address.sixtofour is None and address.teredo is None
    return True


def _resolve(host: str, port: int, *, deadline: float) -> list[tuple]:
    """getaddrinfo with a deadline. It cannot be interrupted, so past the deadline its thread is left behind."""
    found: list[tuple] = []
    errors: list[OSError] = []

    def lookup() -> None:
        try:
            found.extend(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as exc:
            errors.append(exc)

    thread = threading.Thread(target=lookup, name="guarded-http-dns", daemon=True)
    thread.start()
    thread.join(max(deadline - time.monotonic(), 0))
    if thread.is_alive():
        raise TimeoutError
    if errors:
        raise errors[0]
    return found


def _connect(host: str, port: int, *, allowed: bool, deadline: float) -> socket.socket:
    error: OSError | None = None
    for *_, sockaddr in _resolve(host, port, deadline=deadline):
        if not allowed and not _is_public(ipaddress.ip_address(sockaddr[0])):
            error = AddressNotAllowedError(f"{host} resolves to a private address")
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        try:
            return socket.create_connection(sockaddr[:2], remaining)
        except OSError as exc:
            error = exc
    raise error or OSError(f"{host} has no address")


@contextlib.contextmanager
def guarded_post(
    url: str, *, body: bytes, headers: dict[str, str], deadline: float, allowed_private_hosts: frozenset[str]
) -> Iterator[http.client.HTTPResponse]:
    """POST and hand over the response, whatever its status.

    ``deadline`` is a ``time.monotonic()`` value; past it the socket is closed and this
    raises TimeoutError. Other failures are OSError or http.client.HTTPException.
    """
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    secure = parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    allowed = host in allowed_private_hosts
    if not secure and not allowed:
        raise AddressNotAllowedError(f"{host} is not reached over TLS")
    # TLS checks the certificate against the host name, not the address.
    connection = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(
        host, port, timeout=max(deadline - time.monotonic(), 0.001)
    )
    connection._create_connection = lambda *_args, **_kwargs: _connect(  # type: ignore[attr-defined]
        host, port, allowed=allowed, deadline=deadline
    )
    timer: threading.Timer | None = None
    try:
        connection.connect()
        raw = connection.sock

        def stop() -> None:
            with contextlib.suppress(OSError):
                socket.socket.shutdown(raw, socket.SHUT_RDWR)

        # A socket timeout bounds one read; a server that drips bytes needs an end as well.
        timer = threading.Timer(max(deadline - time.monotonic(), 0), stop)
        timer.daemon = True
        timer.start()
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        connection.request("POST", path, body=body, headers=headers)
        with connection.getresponse() as response:
            yield response
        if time.monotonic() >= deadline:
            raise TimeoutError
    except (OSError, http.client.HTTPException) as exc:
        if time.monotonic() >= deadline and not isinstance(exc, TimeoutError):
            raise TimeoutError from exc
        raise
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()
