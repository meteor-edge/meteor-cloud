# ruff: noqa: F811  (pytest fixtures imported from test_hub_api)
"""MeteorHub apps published by platform admins: checks, listing, install, unlist, remove."""

from __future__ import annotations

import io
import shutil
import tarfile
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.models import AuditEvent
from app.hub.catalog import CATALOG_DIR
from app.hub.models import HubPublishedApp
from app.identity.models import User
from tests.conftest import auth_header, create_user
from tests.test_hub_api import _device, _install, _url, devices_finish, org, platform_tag  # noqa: F401

URL = "/api/v1/platform/hub/apps"
PASSWORD = {"web_password": "correct-horse-battery"}


def _admin(client: TestClient, db: Session, email: str = "root@example.com") -> dict[str, str]:
    user = create_user(db, email=email)
    user.is_superuser = True
    db.commit()
    return auth_header(client, email)


def _app_folder(tmp_path: Path, slug: str = "my-monitor", version: str = "2.5.13-1") -> Path:
    """A copy of a shipped app under another name."""
    folder = tmp_path / slug
    shutil.copytree(CATALOG_DIR / "uptime-kuma", folder)
    manifest = folder / "app.toml"
    text = manifest.read_text()
    text = text.replace('slug = "uptime-kuma"', f'slug = "{slug}"').replace(
        'title = "Uptime Kuma"', 'title = "My Monitor"'
    )
    manifest.write_text(text.replace('version = "2.5.13-1"', f'version = "{version}"'))
    return folder


def _tar(folder: Path, *, extra: list[tarfile.TarInfo] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.add(folder, arcname=folder.name)
        for info in extra or []:
            archive.addfile(info, io.BytesIO(b"x" * info.size) if info.isfile() else None)
    return buffer.getvalue()


def _publish(client: TestClient, headers, data: bytes):
    return client.post(URL, headers=headers, files={"file": ("app.tar.gz", data, "application/gzip")})


def test_only_platform_admins_publish(client: TestClient, db_session: Session, org, tmp_path: Path) -> None:
    _, owner_headers = org  # an organization owner is not a platform admin
    data = _tar(_app_folder(tmp_path))
    assert _publish(client, owner_headers, data).status_code == 403
    assert client.get(URL, headers=owner_headers).status_code == 403
    assert db_session.scalar(select(HubPublishedApp)) is None


def test_published_app_shows_installs_and_unlists(client: TestClient, db_session: Session, org, tmp_path: Path) -> None:
    organization, headers = org
    admin = _admin(client, db_session)
    created = _publish(client, admin, _tar(_app_folder(tmp_path)))
    assert created.status_code == 201, created.text
    assert created.json()["slug"] == "my-monitor" and created.json()["listed"] is True

    apps = {app["slug"]: app for app in client.get(_url(organization, "/apps"), headers=headers).json()}
    assert apps["my-monitor"]["published"] is True and apps["uptime-kuma"]["published"] is False
    detail = client.get(_url(organization, "/apps/my-monitor"), headers=headers).json()
    assert "Uptime Kuma" in detail["readme"]

    device = _device(db_session, organization)
    installed = _install(client, organization, headers, device, PASSWORD, slug="my-monitor")
    assert installed.status_code == 201, installed.text
    listing = client.get(URL, headers=admin).json()
    assert listing[0]["installed_on"] == 1

    # Unlisted: gone from the hub, no new installs, but the device that runs it keeps its settings.
    assert client.patch(f"{URL}/my-monitor", headers=admin, json={"listed": False}).json()["listed"] is False
    assert "my-monitor" not in {a["slug"] for a in client.get(_url(organization, "/apps"), headers=headers).json()}
    other = _device(db_session, organization, "pi-2")
    refused = _install(client, organization, headers, other, PASSWORD, slug="my-monitor")
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "hub_app_unlisted"
    again = _install(client, organization, headers, device, PASSWORD, slug="my-monitor")
    assert again.status_code == 201, again.text

    # Still installed: it can't be removed.
    assert client.delete(f"{URL}/my-monitor", headers=admin).status_code == 409
    actions = set(db_session.scalars(select(AuditEvent.action).where(AuditEvent.resource_type == "hub_app")))
    assert actions == {"hub_app.publish", "hub_app.unlist"}


def test_new_version_and_remove(client: TestClient, db_session: Session, tmp_path: Path) -> None:
    admin = _admin(client, db_session)
    assert _publish(client, admin, _tar(_app_folder(tmp_path / "a"))).status_code == 201
    same = _publish(client, admin, _tar(_app_folder(tmp_path / "b")))
    assert same.status_code == 409 and same.json()["error"]["code"] == "hub_app_version_exists"
    newer = _publish(client, admin, _tar(_app_folder(tmp_path / "c", version="2.5.14-1")))
    assert newer.status_code == 201 and newer.json()["version"] == "2.5.14-1"
    older = _publish(client, admin, _tar(_app_folder(tmp_path / "o", version="2.5.13-9")))
    assert older.status_code == 422 and "not newer" in older.json()["error"]["message"]
    assert client.delete(f"{URL}/my-monitor", headers=admin).status_code == 204
    assert db_session.scalar(select(HubPublishedApp)) is None
    assert client.delete(f"{URL}/uptime-kuma", headers=admin).status_code == 404


def _refused(client: TestClient, headers, data: bytes) -> str:
    response = _publish(client, headers, data)
    assert response.status_code == 422, response.text
    return response.json()["error"]["message"]


def test_uploads_are_checked(client: TestClient, db_session: Session, tmp_path: Path) -> None:
    admin = _admin(client, db_session)
    # A shipped app's name.
    shipped = tmp_path / "s" / "uptime-kuma"
    shutil.copytree(CATALOG_DIR / "uptime-kuma", shipped)
    assert "shipped app" in _refused(client, admin, _tar(shipped))
    # The shipped catalog's rules: an image without a digest.
    folder = _app_folder(tmp_path / "d")
    manifest = folder / "app.toml"
    manifest.write_text(manifest.read_text().replace("image_digest = ", "# image_digest = "))
    assert "digest" in _refused(client, admin, _tar(folder))
    # Paths out of the folder, and links.
    good = _app_folder(tmp_path / "e")
    escape = tarfile.TarInfo("my-monitor/../../evil.txt")
    escape.size = 1
    assert "inside the app folder" in _refused(client, admin, _tar(good, extra=[escape]))
    link = tarfile.TarInfo("my-monitor/files/link")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    assert "no links" in _refused(client, admin, _tar(good, extra=[link]))
    # Images built with MeteorCloud are for shipped apps only; so is being hidden.
    bridge = tmp_path / "f" / "my-bridge"
    shutil.copytree(CATALOG_DIR / "meteor-bridge", bridge)
    manifest = bridge / "app.toml"
    manifest.write_text(manifest.read_text().replace('slug = "meteor-bridge"', 'slug = "my-bridge"'))
    message = _refused(client, admin, _tar(bridge))
    assert "built with MeteorCloud" in message and "hidden" in message
    assert "not a .tar.gz" in _refused(client, admin, b"plain text")
    # The license must be a file of the app, and the texts users read UTF-8.
    leak = _app_folder(tmp_path / "g")
    manifest = leak / "app.toml"
    manifest.write_text(manifest.read_text().replace('file = "LICENSE.md"', 'file = "/proc/self/environ"'))
    assert "not a file of the app" in _refused(client, admin, _tar(leak))
    latin = _app_folder(tmp_path / "h")
    (latin / "README.md").write_bytes("Gr\xfc\xdfe".encode("latin-1"))
    assert "UTF-8" in _refused(client, admin, _tar(latin))
    assert db_session.scalar(select(HubPublishedApp)) is None
    assert db_session.scalar(select(User).where(User.email == "root@example.com")) is not None
