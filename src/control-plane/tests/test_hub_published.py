# ruff: noqa: F811  (pytest fixtures imported from test_hub_api)
"""MeteorHub apps published by platform admins: checks, listing, install, unlist, remove."""

from __future__ import annotations

import io
import re
import shutil
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.artifacts.image_digest import DigestResolutionError
from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.deployments.service import DeploymentService
from app.hub.catalog import CATALOG_DIR, CatalogError
from app.hub.drafts import slug_of
from app.hub.models import HubLocalLogin, HubPublishedApp
from app.hub.publishing import HubPublishing, pin_images
from app.identity.models import User
from tests.conftest import auth_header, create_user
from tests.test_hub_api import _device, _install, _url, devices_finish, org, platform_tag  # noqa: F401
from tests.test_registry_catalog import FakeRegistry

URL = "/api/v1/platform/hub/apps"
PASSWORD = {"web_password": "correct-horse-battery"}


def _unreachable(image: str) -> str:
    raise DigestResolutionError("Registry unreachable.")


@pytest.fixture(autouse=True)
def no_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks a real registry; those that need an answer give their own."""
    monkeypatch.setattr("app.hub.publishing.resolve_image_digest", _unreachable)


def _admin(client: TestClient, db: Session, email: str = "root@example.com") -> dict[str, str]:
    user = create_user(db, email=email)
    user.is_superuser = True
    db.commit()
    return auth_header(client, email)


def _app_folder(tmp_path: Path, slug: str = "my-monitor", version: str = "2.5.13-2") -> Path:
    """A copy of a shipped app under another name."""
    folder = tmp_path / slug
    shutil.copytree(CATALOG_DIR / "uptime-kuma", folder)
    manifest = folder / "app.toml"
    text = manifest.read_text()
    text = text.replace('slug = "uptime-kuma"', f'slug = "{slug}"').replace(
        'title = "Uptime Kuma"', 'title = "My Monitor"'
    )
    manifest.write_text(text.replace('version = "2.5.13-2"', f'version = "{version}"'))
    return folder


def _bus_app(tmp_path: Path) -> Path:
    """An app of one's own that needs the local broker, installed first."""
    folder = tmp_path / "my-flows"
    shutil.copytree(CATALOG_DIR / "node-red", folder)
    manifest = folder / "app.toml"
    text = manifest.read_text().replace('slug = "node-red"', 'slug = "my-flows"')
    manifest.write_text(text.replace('user = "nodered"', 'user = "myflows"'))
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
    assert client.delete(f"{URL}/uptime-kuma", headers=admin).status_code == 404  # comes with MeteorCloud


def test_unlist_and_remove_during_an_install(
    client: TestClient, db_session: Session, org, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deploying the broker first commits: what a platform admin did by then counts."""
    organization, headers = org
    admin = _admin(client, db_session)
    assert _publish(client, admin, _tar(_bus_app(tmp_path))).status_code == 201
    row = db_session.scalar(select(HubPublishedApp))
    device = _device(db_session, organization)
    deploy = DeploymentService.create_deployment

    def install():
        return _install(client, organization, headers, device, PASSWORD, slug="my-flows")

    def unlisted_meanwhile(self, **kwargs):
        result = deploy(self, **kwargs)
        row.listed = False
        db_session.commit()
        return result

    monkeypatch.setattr(DeploymentService, "create_deployment", unlisted_meanwhile)
    refused = install()
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "hub_app_unlisted", refused.text
    assert client.get(URL, headers=admin).json()[0]["installed_on"] == 0

    # Removed: a later app with the same broker login gets a new password.
    login = select(HubLocalLogin.username).where(HubLocalLogin.username.in_(["myflows", "nodered"]))
    assert set(db_session.scalars(login)) == {"myflows", "nodered"}
    assert client.delete(f"{URL}/my-flows", headers=admin).status_code == 204
    assert set(db_session.scalars(login)) == {"nodered"}


def _refused(client: TestClient, headers, data: bytes) -> str:
    response = _publish(client, headers, data)
    assert response.status_code == 422, response.text
    return response.json()["error"]["message"]


def test_uploads_are_checked(client: TestClient, db_session: Session, tmp_path: Path) -> None:
    admin = _admin(client, db_session)
    # A shipped app, unchanged.
    shipped = tmp_path / "s" / "uptime-kuma"
    shutil.copytree(CATALOG_DIR / "uptime-kuma", shipped)
    assert _publish(client, admin, _tar(shipped)).status_code == 409
    # The broker other apps share stays as it is.
    broker = tmp_path / "m" / "mosquitto"
    shutil.copytree(CATALOG_DIR / "mosquitto", broker)
    manifest = broker / "app.toml"
    manifest.write_text(manifest.read_text().replace('version = "2', 'version = "3'))
    assert "need it as it is" in _refused(client, admin, _tar(broker))
    # An image without a digest that cannot be looked up.
    folder = _app_folder(tmp_path / "d")
    manifest = folder / "app.toml"
    manifest.write_text(manifest.read_text().replace("image_digest = ", "# image_digest = "))
    assert "could not look up the image" in _refused(client, admin, _tar(folder))
    # Paths out of the folder, and links.
    good = _app_folder(tmp_path / "e")
    escape = tarfile.TarInfo("my-monitor/../../evil.txt")
    escape.size = 1
    assert "inside the app folder" in _refused(client, admin, _tar(good, extra=[escape]))
    link = tarfile.TarInfo("my-monitor/files/link")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    assert "no links" in _refused(client, admin, _tar(good, extra=[link]))
    junk = tarfile.TarInfo("my-monitor/__MACOSX/large")
    junk.size = 20 * 1024 * 1024
    assert "MB unpacked" in _refused(client, admin, _tar(good, extra=[junk]))
    # Images built with MeteorCloud are for shipped apps only; so is being hidden.
    bridge = tmp_path / "f" / "my-bridge"
    shutil.copytree(CATALOG_DIR / "meteor-bridge", bridge)
    manifest = bridge / "app.toml"
    manifest.write_text(manifest.read_text().replace('slug = "meteor-bridge"', 'slug = "my-bridge"'))
    message = _refused(client, admin, _tar(bridge))
    assert "built with MeteorCloud" in message and "hidden" in message
    assert "bridge's identity" in message and "platform values" in message
    # The broker's password file is not for an uploaded template.
    logins = _bus_app(tmp_path / "l")
    (logins / "files" / "settings.js").write_text("// ${hub_passwd}")
    with (logins / "app.toml").open("a") as manifest_file:
        manifest_file.write("\ntemplate = true\n")
    assert "platform values" in _refused(client, admin, _tar(logins))
    manifest = logins / "app.toml"
    manifest.write_text(manifest.read_text().replace('"files/settings.js"', '"./files//settings.js"'))
    assert "platform values" in _refused(client, admin, _tar(logins))
    # "$$" is a plain "$": no platform value is read.
    plain = _app_folder(tmp_path / "p")
    manifest = plain / "app.toml"
    text = manifest.read_text()
    service = '[[stack.services]]\nenvironment = { A = "${hub_x}" }\n'
    manifest.write_text("hidden = true\n" + text.replace("[[stack.services]]\n", service, 1))
    assert "platform values" in _refused(client, admin, _tar(plain))
    manifest.write_text(manifest.read_text().replace("${hub_x}", "$${hub_x}"))
    message = _refused(client, admin, _tar(plain))
    assert "hidden" in message and "platform values" not in message
    # An install could not store a longer version.
    assert "at most 50" in _refused(client, admin, _tar(_app_folder(tmp_path / "v", version="1." * 24 + "1-1")))
    assert "not a .zip or .tar.gz" in _refused(client, admin, b"plain text")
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


NEW_DIGEST = "sha256:" + "ab" * 32


def _zip(folder: Path) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path in folder.rglob("*"):
            if path.is_file():
                archive.write(path, f"{folder.name}/{path.relative_to(folder)}")
        archive.writestr(f"__MACOSX/{folder.name}/._app.toml", b"\x00\x05")
        archive.writestr(f"{folder.name}/.DS_Store", b"\x00")
    return buffer.getvalue()


def test_a_zip_is_an_upload_too(client: TestClient, db_session: Session, tmp_path: Path) -> None:
    admin = _admin(client, db_session)
    folder = _app_folder(tmp_path)
    created = _publish(client, admin, _zip(folder))
    assert created.status_code == 201, created.text
    files = client.get(f"{URL}/my-monitor/files", headers=admin).json()["files"]
    assert {f["path"] for f in files} == {
        p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts
    }
    # What is downloaded can be edited and uploaded again.
    archive = client.get(f"{URL}/my-monitor/archive", headers=admin)
    assert archive.headers["content-type"] == "application/zip"
    assert _publish(client, admin, archive.content).json()["error"]["code"] == "hub_app_version_exists"

    buffer = io.BytesIO(_zip(folder))
    with zipfile.ZipFile(buffer, "a") as extra:
        extra.writestr("my-monitor/../../evil.txt", "x")
    assert "inside the app folder" in _refused(client, admin, buffer.getvalue())
    buffer = io.BytesIO(_zip(folder))
    with zipfile.ZipFile(buffer, "a") as extra:
        link = zipfile.ZipInfo("my-monitor/files/link")
        link.external_attr = 0o120777 << 16
        extra.writestr(link, "/etc/passwd")
    assert "no links" in _refused(client, admin, buffer.getvalue())


def _edited(client: TestClient, admin, slug: str, **changes: str) -> list[dict]:
    """The app's files with replacements in app.toml, as the console's editor sends them."""
    files = client.get(f"{URL}/{slug}/files", headers=admin).json()["files"]
    manifest = next(f for f in files if f["path"] == "app.toml")
    for old, new in changes.items():
        assert old in manifest["text"]
        manifest["text"] = manifest["text"].replace(old, new)
    return files


def test_a_shipped_app_gets_a_new_version_and_goes_back(
    client: TestClient, db_session: Session, org, monkeypatch: pytest.MonkeyPatch
) -> None:
    organization, headers = org
    admin = _admin(client, db_session)
    monkeypatch.setattr("app.hub.publishing.resolve_image_digest", lambda image: NEW_DIGEST)
    source = client.get(f"{URL}/uptime-kuma/files", headers=admin).json()
    assert source["builtin"] is True and source["version"] == "2.5.13-2"
    assert client.get(f"{URL}/uptime-kuma/files", headers=headers).status_code == 403

    # The same version again is refused; a new image tag gets its own digest.
    same = client.post(f"{URL}/files", headers=admin, json={"files": source["files"]})
    assert same.status_code == 409
    image = "louislam/uptime-kuma:2.5."
    files = _edited(client, admin, "uptime-kuma", **{"2.5.13-2": "2.5.14-1", f"{image}13": f"{image}14"})
    published = client.post(f"{URL}/files", headers=admin, json={"files": files})
    assert published.status_code == 201, published.text
    assert published.json()["builtin"] is True
    manifest = _edited(client, admin, "uptime-kuma")
    text = next(f["text"] for f in manifest if f["path"] == "app.toml")
    assert text.count("image_digest") == 1 and f'image_digest = "{NEW_DIGEST}"' in text

    app = client.get(_url(organization, "/apps/uptime-kuma"), headers=headers).json()
    assert app["version"] == "2.5.14-1" and app["published"] is True
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device, PASSWORD, slug="uptime-kuma").status_code == 201

    # Not a version the admin has not seen.
    stale = client.delete(f"{URL}/uptime-kuma", headers=admin, params={"version": "2.5.13-9"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "hub_app_changed"
    # Removing it goes back to the version that comes with MeteorCloud, also while it is installed.
    assert client.delete(f"{URL}/uptime-kuma", headers=admin).status_code == 204
    assert client.get(_url(organization, "/apps/uptime-kuma"), headers=headers).json()["version"] == "2.5.13-2"


def test_a_shipped_version_that_caught_up_wins(client: TestClient, db_session: Session) -> None:
    admin = _admin(client, db_session)
    files = _edited(client, admin, "uptime-kuma", **{"2.5.13-2": "2.5.13-3"})
    assert client.post(f"{URL}/files", headers=admin, json={"files": files}).status_code == 201
    assert client.get(f"{URL}/uptime-kuma/files", headers=admin).json()["version"] == "2.5.13-3"
    db_session.scalar(select(HubPublishedApp)).version = "2.5.12-9"  # as if MeteorCloud shipped a newer one since
    db_session.commit()
    source = client.get(f"{URL}/uptime-kuma/files", headers=admin).json()
    assert source["version"] == "2.5.13-2" and source["builtin"] is True


def test_a_new_app_from_the_form(
    client: TestClient, db_session: Session, org, monkeypatch: pytest.MonkeyPatch
) -> None:
    organization, headers = org
    admin = _admin(client, db_session)
    monkeypatch.setattr("app.hub.publishing.resolve_image_digest", lambda image: NEW_DIGEST)
    form = {
        "title": 'My "Web" Page',
        "summary": "A small web page for the shop floor.",
        "homepage": "https://example.com",
        "image": "nginx:1.29.1-alpine",
        "web_port": 80,
        "device_port": 8088,
        "web_login": False,
        "data_folders": ["/data", "/var/cache/nginx"],
        "environment": [{"name": "GREETING", "value": 'say "hi" \\ $bye ${user}'}],
        "memory_mb": 64,
    }
    assert client.post(f"{URL}/draft", headers=headers, json=form).status_code == 403
    draft = client.post(f"{URL}/draft", headers=admin, json=form)
    assert draft.status_code == 200, draft.text
    assert draft.json()["slug"] == "my-web-page" and draft.json()["version"] == "1.29.1-1"
    assert db_session.scalar(select(HubPublishedApp)) is None
    assert "$$bye" in next(f["text"] for f in draft.json()["files"] if f["path"] == "app.toml")
    created = client.post(f"{URL}/files", headers=admin, json={"files": draft.json()["files"]})
    assert created.status_code == 201, created.text
    device = _device(db_session, organization)
    installed = _install(client, organization, headers, device, {}, slug="my-web-page")
    assert installed.status_code == 201, installed.text
    assert client.post(f"{URL}/draft", headers=admin, json=form).json()["error"]["code"] == "hub_app_exists"

    # The smallest form: an image without a page.
    small = {k: form[k] for k in ("summary", "homepage")} | {"title": "Worker", "image": "busybox"}
    files = client.post(f"{URL}/draft", headers=admin, json=small).json()["files"]
    assert client.post(f"{URL}/files", headers=admin, json={"files": files}).status_code == 201


def test_digests_belong_to_their_image(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> None:
    text = f'[stack]\n\n[[stack.services]]\nimage = "web:2"\nimage_digest = "{NEW_DIGEST}"\n'

    def pinned(text: str, lookup) -> str:
        return pin_images(text, tomllib.loads(text), None, lookup)

    assert pinned(text, lambda image: NEW_DIGEST) == text
    assert pinned(text, _unreachable) == text  # a registry only the devices can read
    with pytest.raises(CatalogError, match="not the one of web:2"):
        pinned(text, lambda image: "sha256:" + "cd" * 32)
    # Written in a way no line can be added to: refused, never published with another image's digest.
    before = tomllib.loads(text)["stack"]["services"][0]["image_digest"]
    for same in (text.replace("stack.services", 'stack."services"'), text.replace('"web:2"', '"""\nweb:2"""')):
        old = SimpleNamespace(stack=SimpleNamespace(services=[SimpleNamespace(image="web:1", image_digest=before)]))
        with pytest.raises(CatalogError, match="write image_digest"):
            pin_images(same, tomllib.loads(same), old, lambda image: "sha256:" + "cd" * 32)
        assert pinned(same, lambda image: NEW_DIGEST) == same
    for wrong in ("[[stack]]\nservices = 1\n", '[stack]\n[[stack.services]]\nimage = "a"\nimage_digest = ["x"]\n'):
        assert pinned(wrong, _unreachable) == wrong  # left to the full check

    # MeteorHub's own images come from this installation's registry, not over the internet.
    registry = FakeRegistry()
    registry.images["hub/web"] = {"1.0": NEW_DIGEST}
    monkeypatch.setattr("app.registry.catalog.registry_client", lambda session, settings: registry)
    monkeypatch.setattr(get_settings(), "registry_provider", "distribution")
    monkeypatch.setattr(get_settings(), "registry_public_host", "registry.example.com")
    publishing = HubPublishing(db_session)
    assert publishing._digest("registry.example.com/hub/web:1.0") == NEW_DIGEST
    with pytest.raises(DigestResolutionError, match="not in this installation"):
        publishing._digest("registry.example.com/hub/web:2.0")


def test_a_version_of_a_shipped_app_cannot_break_the_hub(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    admin = _admin(client, db_session)

    def publish(**changes: str):
        files = _edited(client, admin, "uptime-kuma", **changes)
        return client.post(f"{URL}/files", headers=admin, json={"files": files})

    circle = publish(**{"2.5.13-2": "2.5.13-2-1", "requires = { ": 'requires = { apps = ["uptime-kuma"], '})
    assert circle.status_code == 422 and "can only require" in circle.json()["error"]["message"]

    assert publish(**{"2.5.13-2": "2.5.13-2-1"}).status_code == 201
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device, PASSWORD, slug="uptime-kuma").status_code == 201
    assert client.patch(f"{URL}/uptime-kuma", headers=admin, json={"listed": False}).status_code == 200

    # MeteorCloud has caught up: its version is in use, and devices are not offered an older one.
    row = db_session.scalar(select(HubPublishedApp))
    row.version = "2.5.12-9"
    db_session.commit()
    item = client.get(_url(organization, "/installed"), headers=headers).json()[0]
    assert item["version"] == item["latest_version"] == "2.5.13-2-1"
    # The next version of one's own is in the hub again, whatever the old one was.
    assert publish(**{"2.5.13-2": "2.5.13-2-2"}).json()["listed"] is True

    # A name MeteorCloud took for a helper app since is MeteorCloud's.
    row = db_session.scalar(select(HubPublishedApp))
    row.slug = "mosquitto"
    row.version = "99.0-1"
    db_session.commit()
    source = client.get(f"{URL}/mosquitto/files", headers=admin).json()
    assert source["builtin"] is True and source["version"] != "99.0-1"


@pytest.mark.parametrize("title", ["3D printer monitoring for the whole shop floor", "C++", "--", "Größe & Gewicht"])
def test_every_name_gives_a_valid_slug(title: str) -> None:
    assert re.fullmatch(r"[a-z][a-z0-9-]{1,40}", slug_of(title))
