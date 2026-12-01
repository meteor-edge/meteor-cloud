"""Resolving an image tag to its digest (external image artifacts are pinned with it).

The API side is in test_registry_artifacts.py (external images)."""

from __future__ import annotations

import pytest

from app.artifacts import image_digest
from app.artifacts.image_digest import DigestResolutionError, parse_reference, resolve_image_digest

DIGEST = "sha256:" + "ab" * 32


@pytest.mark.parametrize(
    ("image", "registry", "repository", "tag", "name"),
    [
        ("nginx", "registry-1.docker.io", "library/nginx", "latest", "nginx"),
        ("nginx:1.27-alpine", "registry-1.docker.io", "library/nginx", "1.27-alpine", "nginx"),
        ("grafana/grafana:11.0.0", "registry-1.docker.io", "grafana/grafana", "11.0.0", "grafana/grafana"),
        ("ghcr.io/meteor-edge/app:1.0", "ghcr.io", "meteor-edge/app", "1.0", "ghcr.io/meteor-edge/app"),
        (
            "registry.example.com:5000/team/app",
            "registry.example.com:5000",
            "team/app",
            "latest",
            "registry.example.com:5000/team/app",
        ),
    ],
)
def test_parse_reference(image: str, registry: str, repository: str, tag: str, name: str) -> None:
    ref = parse_reference(image)
    assert (ref.registry, ref.repository, ref.tag, ref.name) == (registry, repository, tag, name)


def test_reference_with_digest_needs_no_lookup() -> None:
    assert resolve_image_digest(f"nginx@{DIGEST}") == DIGEST


def test_resolve_follows_the_anonymous_token_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []

    def fake_request(url: str, *, method: str, headers: dict[str, str]):
        calls.append((url, headers))
        if url.startswith("https://auth.docker.io/token"):
            return 200, {}, b'{"token": "anon"}'
        if headers.get("Authorization") == "Bearer anon":
            return 200, {"docker-content-digest": DIGEST}, b""
        challenge = 'Bearer realm="https://auth.docker.io/token",service="registry.docker.io"'
        return 401, {"www-authenticate": challenge}, b""

    monkeypatch.setattr(image_digest, "_request", fake_request)
    assert resolve_image_digest("nginx:1.27") == DIGEST
    assert calls[0][0] == "https://registry-1.docker.io/v2/library/nginx/manifests/1.27"
    assert "scope=repository%3Alibrary%2Fnginx%3Apull" in calls[1][0]


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "localhost"])
def test_private_registries_are_not_contacted(host: str) -> None:
    with pytest.raises(DigestResolutionError):
        image_digest._require_public_host(f"https://{host}/v2/")


def test_plain_http_is_not_contacted() -> None:
    with pytest.raises(DigestResolutionError):
        image_digest._require_public_host("http://registry.example.com/v2/")
