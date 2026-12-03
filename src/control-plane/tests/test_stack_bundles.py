"""Stack bundles: files next to compose.yaml, saved as one zip; archive imports read defensively."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import stat
import tarfile
import uuid
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind, validate_artifact_spec
from app.artifacts.models import Artifact
from app.artifacts.stack_bundles import (
    BundleLimits,
    build_bundle,
    check_files,
    parse_dotenv,
    read_archive,
    read_bundle,
)
from app.artifacts.stacks import render_compose
from app.audit.models import AuditEvent
from app.core.exceptions import ValidationAppError
from app.deployments.install import effective_spec
from tests.storage import InMemoryObjectStorage
from tests.test_stacks import _save, _setup, fake_registry, stacks  # noqa: F401 (fixtures)

LIMITS = BundleLimits(max_bytes=4 * 1024 * 1024, max_file_bytes=2 * 1024 * 1024, max_files=20)
NGINX_CONF = b"server { listen 80; root /usr/share/nginx/html; }\n"
INDEX = b"<h1>hello</h1>\n"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


WEB = {
    "name": "web-stack",
    "services": [
        {
            "name": "web",
            "image": "nginx:1.27",
            "ports": ["8080:80"],
            "files": ["./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro", "./html/:/usr/share/nginx/html:ro"],
        }
    ],
    "files": [
        {"path": "nginx/nginx.conf", "content_base64": _b64(NGINX_CONF)},
        {"path": "html/index.html", "content_base64": _b64(INDEX)},
    ],
}


def _zip(entries: dict[str, bytes], *, modes: dict[str, int] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if modes and name in modes:
                info.create_system = 3
                info.external_attr = modes[name] << 16
            archive.writestr(info, data)
    return out.getvalue()


def _tgz(entries: dict[str, bytes], *, links: dict[str, str] | None = None) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            archive.addfile(info)
    return out.getvalue()


# ---------------------------------------------------------------- spec and rendering


def test_file_mounts_render_between_volumes_and_host_paths() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {
            "project_name": "web",
            "services": [
                {
                    "name": "web",
                    "image": "nginx:1.27",
                    "volumes": ["cache:/var/cache/nginx"],
                    "files": ["./nginx.conf:/etc/nginx/nginx.conf:ro"],
                    "binds": ["/opt/logs:/var/log/nginx"],
                }
            ],
            "files": [{"path": "nginx.conf", "size_bytes": 3, "sha256": "a" * 64}],
        },
    )
    assert spec is not None
    compose = render_compose(spec)
    assert (
        '    volumes:\n      - "cache:/var/cache/nginx"\n      - "./nginx.conf:/etc/nginx/nginx.conf:ro"\n'
        '      - "/opt/logs:/var/log/nginx"\n' in compose
    )


@pytest.mark.parametrize(
    ("mounts", "files", "message"),
    [
        (["./missing.conf:/etc/x.conf"], [], "missing.conf is not a file or folder of the stack"),
        (["./conf/:/etc/conf"], ["other/a.conf"], "conf is not a file or folder"),
        (["../etc/passwd:/x"], [], "is not ./path/in/stack"),
        (["./a/../b:/x"], ["b"], "no empty, . or .. parts"),
        (["/etc/passwd:/x"], [], "is not ./path/in/stack"),
        (["./a.conf:/run/secrets/x"], ["a.conf"], "nothing can be mounted at"),
        (["./a.conf:/etc/a", "./b.conf:/etc/a"], ["a.conf", "b.conf"], "two stack files are mounted at /etc/a"),
        (["./compose.yaml:/x"], [], "Compose file is written at compose.yaml"),
        (["./data:/var/lib/app:rw"], ["data/seed"], "mounted read-only"),
        (["./config:/${DEST}"], ["config"], "not allowed in file mounts"),
    ],
)
def test_bad_file_mounts_are_refused(mounts: list[str], files: list[str], message: str) -> None:
    with pytest.raises(ValidationAppError, match=message.replace(".", r"\.").replace("/", "/")):
        validate_artifact_spec(
            ArtifactKind.DOCKER_COMPOSE,
            {
                "project_name": "web",
                "services": [{"name": "web", "image": "nginx:1.27", "files": mounts}],
                "files": [{"path": path, "size_bytes": 1, "sha256": "a" * 64} for path in files],
            },
        )


def test_a_folder_mount_matches_the_files_under_it() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {
            "project_name": "web",
            "services": [{"name": "web", "image": "nginx:1.27", "files": ["./site/:/usr/share/nginx/html"]}],
            "files": [{"path": "site/css/a.css", "size_bytes": 1, "sha256": "a" * 64}],
        },
    )
    assert spec is not None and spec["files"][0]["path"] == "site/css/a.css"


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"../x": b""}, "no empty, . or .. parts"),
        ({"/etc/x": b""}, "relative to the stack"),
        ({"a\\b": b""}, "relative to the stack"),
        ({"compose.yaml": b""}, "Compose file is written at compose.yaml"),
        ({"compose.yaml/config.json": b""}, "Compose file is written at compose.yaml"),
        ({"a": b"", "a/b": b""}, "a is a file and a folder"),
        ({"A.conf": b"", "a.conf": b""}, "differ only in upper and lower case"),
        ({"big": b"x" * (LIMITS.max_file_bytes + 1)}, "a stack file has at most"),
        ({f"f{n}": b"" for n in range(21)}, "at most 20 files"),
        ({f"f{n}": b"x" * (LIMITS.max_file_bytes) for n in range(3)}, "together; at most"),
    ],
)
def test_bundle_files_are_checked(files: dict[str, bytes], message: str) -> None:
    with pytest.raises(ValidationAppError, match=message):
        check_files(files, LIMITS)


def test_bundles_are_deterministic_zips_with_compose_first() -> None:
    files = {"nginx/nginx.conf": NGINX_CONF, "html/index.html": INDEX}
    first = build_bundle("services: {}\n", files)
    assert first == build_bundle("services: {}\n", dict(reversed(list(files.items()))))
    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        names = archive.namelist()
        assert names == ["compose.yaml", "html/index.html", "nginx/nginx.conf"]
        assert all(stat.S_IMODE(info.external_attr >> 16) == 0o644 for info in archive.infolist())
    assert read_bundle(first) == files


def test_dotenv_values_are_read() -> None:
    text = "# comment\nexport A=1\nB = 'two words'\nC=\"x#y\"\nD=plain # note\nE=\"two words\" # note\n\nbad line\n"
    assert parse_dotenv(text) == {"A": "1", "B": "two words", "C": "x#y", "D": "plain", "E": "two words"}


def test_dotenv_quotes_can_be_escaped() -> None:
    text = "A='it\\'s # valid' # note\nB=\"say \\\"hi\\\"\"\nC=\"back\\\\slash\"\n"
    assert parse_dotenv(text) == {"A": "it's # valid", "B": 'say "hi"', "C": "back\\slash"}


def test_file_mounts_are_stored_read_only() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {
            "project_name": "web",
            "services": [{"name": "web", "image": "nginx:1.27", "files": ["./html/:/usr/share/nginx/html"]}],
            "files": [{"path": "html/index.html", "size_bytes": 1, "sha256": "a" * 64}],
        },
    )
    assert spec is not None and spec["services"][0]["files"] == ["./html:/usr/share/nginx/html:ro"]


def test_folders_do_not_count_as_files_and_big_env_files_are_not_shipped() -> None:
    entries = {"compose.yaml": b"services: {}\n", ".env": b"BIG=" + b"x" * (300 * 1024) + b"\n"}
    entries.update({f"d{n}/f": b"x" for n in range(15)})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for n in range(15):
            archive.writestr(f"d{n}/", b"")
        for name, data in entries.items():
            archive.writestr(name, data)
    bundle = read_archive(out.getvalue(), "s.zip", LIMITS)
    assert len(bundle.files) == 15 and ".env" not in bundle.files
    assert bundle.env_files[".env"]["BIG"].startswith("xxx")


# ---------------------------------------------------------------- archive imports


def test_a_zip_with_a_top_folder_is_read() -> None:
    data = _zip(
        {
            "site/compose.yaml": b"services: {}\n",
            "site/nginx/nginx.conf": NGINX_CONF,
            "site/.env": b"DB_PASSWORD=x\nLEVEL=info\n",
            "site/.DS_Store": b"junk",
            "__MACOSX/site/._compose.yaml": b"junk",
            "site/.meteorignore": b"*.log\n",
        }
    )
    bundle = read_archive(data, "site.zip", LIMITS)
    assert bundle.compose_file == "compose.yaml" and bundle.compose == "services: {}\n"
    assert bundle.files == {"nginx/nginx.conf": NGINX_CONF}
    assert bundle.env_files == {".env": {"DB_PASSWORD": "x", "LEVEL": "info"}}


def test_a_tar_gz_is_read() -> None:
    bundle = read_archive(_tgz({"docker-compose.yml": b"services: {}\n", "html/index.html": INDEX}), "s.tgz", LIMITS)
    assert bundle.compose_file == "docker-compose.yml" and bundle.files == {"html/index.html": INDEX}


def _zip_bomb() -> bytes:
    return _zip({"compose.yaml": b"services: {}\n", "bomb.txt": b"\0" * (LIMITS.max_file_bytes - 10)})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_zip({"../compose.yaml": b"x"}), r"cannot leave the archive"),
        (_zip({"/etc/compose.yaml": b"x"}), r"must be relative"),
        (_zip({"C:/compose.yaml": b"x"}), r"must be relative"),
        (_zip({"a\\compose.yaml": b"x"}), r"must be relative"),
        (
            _zip({"compose.yaml": b"x", "link": b"/etc/passwd"}, modes={"link": stat.S_IFLNK | 0o777}),
            r"link is a link",
        ),
        (_tgz({"compose.yaml": b"x"}, links={"escape": "../../etc/passwd"}), r"escape is a link"),
        (_zip({"nginx.conf": b"x"}), r"no compose.yaml"),
        (_zip({"compose.yaml": b"x", "docker-compose.yml": b"y"}), r"more than one Compose file"),
        (_zip({"compose.yaml": b"x", "big": os.urandom(LIMITS.max_file_bytes + 1)}), r"big is larger than"),
        (_zip({"compose.yaml": b"x", **{f"f{n}": b"" for n in range(40)}}), r"more than 20 files"),
        (_zip_bomb(), r"zip bomb"),
        (b"not an archive at all", r"Upload a \.zip or \.tar\.gz"),
        (b"PK\x03\x04broken", r"not a zip"),
        (b"\x1f\x8b\x08broken-gzip", r"could not be read"),
    ],
    ids=lambda value: value if isinstance(value, str) else "archive",
)
def test_malicious_or_broken_archives_are_refused(data: bytes, message: str) -> None:
    with pytest.raises(ValidationAppError, match=message):
        read_archive(data, "upload.zip" if data[:2] == b"PK" else None, LIMITS)


def test_a_gzip_bomb_stops_at_the_cap() -> None:
    inner = io.BytesIO()
    with tarfile.open(fileobj=inner, mode="w") as archive:
        payload = b"\0" * (LIMITS.max_bytes + 1024 * 1024)
        info = tarfile.TarInfo("compose.yaml")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    import gzip

    data = gzip.compress(inner.getvalue())
    with pytest.raises(ValidationAppError, match="larger than|more than"):
        read_archive(data, "bomb.tar.gz", LIMITS)


# ---------------------------------------------------------------- API


@pytest.mark.usefixtures("stacks")
def test_save_stores_a_zip_bundle_with_the_files_listed_in_the_spec(
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
) -> None:
    org, headers = _setup(client, db_session)
    response = _save(client, org.id, headers, WEB)
    assert response.status_code == 201, response.text
    body = response.json()
    artifact = body["artifact"]
    assert artifact["file_name"] == "stack.zip" and artifact["content_type"] == "application/zip"
    assert artifact["spec"]["files"] == [
        {"path": "html/index.html", "size_bytes": len(INDEX), "sha256": hashlib.sha256(INDEX).hexdigest()},
        {"path": "nginx/nginx.conf", "size_bytes": len(NGINX_CONF), "sha256": hashlib.sha256(NGINX_CONF).hexdigest()},
    ]
    assert '"./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro"' in body["compose"]
    assert body["warnings"] == []
    row = db_session.get(Artifact, artifact["id"])
    stored, content_type = object_storage.objects[row.storage_key]
    assert content_type == "application/zip" and row.checksum_sha256 == hashlib.sha256(stored).hexdigest()
    with zipfile.ZipFile(io.BytesIO(stored)) as archive:
        assert archive.read("compose.yaml").decode() == body["compose"]
        assert archive.read("nginx/nginx.conf") == NGINX_CONF
    event = db_session.query(AuditEvent).filter_by(action="artifact.stack_save").one()
    assert event.metadata_["files"] == 2

    # The deploy spec keeps the files list for the agent, and a Deploy cannot replace it.
    spec = effective_spec(row, {}, [])
    assert [item["path"] for item in spec["files"]] == ["html/index.html", "nginx/nginx.conf"]
    with pytest.raises(ValidationAppError, match="come from the artifact"):
        effective_spec(row, {"files": []}, [])

    files = client.get(f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/stack-files", headers=headers)
    assert files.status_code == 200, files.text
    assert [(item["path"], item["text"]) for item in files.json()["files"]] == [
        ("html/index.html", INDEX.decode()),
        ("nginx/nginx.conf", NGINX_CONF.decode()),
    ]


@pytest.mark.usefixtures("stacks")
def test_unmounted_files_warn_and_missing_files_fail(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    extra = {**WEB, "files": [*WEB["files"], {"path": "notes.txt", "content_base64": _b64(b"hi")}]}
    preview = client.post(f"/api/v1/organizations/{org.id}/artifacts/stacks/preview", headers=headers, json=extra)
    assert preview.status_code == 200, preview.text
    assert [(w["code"], w["field"]) for w in preview.json()["warnings"]] == [("unused_file", "files.notes.txt")]

    missing = {**WEB, "files": WEB["files"][:1]}
    response = _save(client, org.id, headers, missing)
    assert response.status_code == 422 and "./html is not a file or folder" in response.text


@pytest.mark.usefixtures("stacks")
def test_kept_files_are_copied_from_the_earlier_version(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    first = _save(client, org.id, headers, WEB).json()["artifact"]
    changed = b"server { listen 81; }\n"
    second = _save(
        client,
        org.id,
        headers,
        WEB,
        files=[
            {"path": "nginx/nginx.conf", "content_base64": _b64(changed)},
            {"path": "html/index.html", "keep": True},
        ],
        files_from=first["id"],
    )
    assert second.status_code == 201, second.text
    listed = client.get(
        f"/api/v1/organizations/{org.id}/artifacts/{second.json()['artifact']['id']}/stack-files", headers=headers
    ).json()["files"]
    assert {item["path"]: item["text"] for item in listed} == {
        "html/index.html": INDEX.decode(),
        "nginx/nginx.conf": changed.decode(),
    }
    # keep needs a version that has the file.
    bad = _save(client, org.id, headers, WEB, files=[{"path": "other.txt", "keep": True}], files_from=first["id"])
    assert bad.status_code == 422 and "not a file of the version" in bad.text
    no_source = _save(client, org.id, headers, WEB, files=[{"path": "html/index.html", "keep": True}])
    assert no_source.status_code == 422 and "keep needs files_from" in no_source.text
    unknown = _save(
        client, org.id, headers, WEB, files=[{"path": "html/index.html", "keep": True}], files_from=str(uuid.uuid4())
    )
    assert unknown.status_code == 404


@pytest.mark.usefixtures("stacks")
def test_file_limits_come_from_settings(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    big = {**WEB, "files": [*WEB["files"], {"path": "big.bin", "content_base64": _b64(b"x" * (11 * 1024 * 1024))}]}
    response = _save(client, org.id, headers, big)
    assert response.status_code == 422 and "a stack file has at most" in response.text
    not_b64 = {**WEB, "files": [{"path": "nginx/nginx.conf", "content_base64": "%%%"}]}
    assert "not base64" in _save(client, org.id, headers, not_b64).text


@pytest.mark.usefixtures("stacks")
def test_import_reads_an_archive_without_saving(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    org, headers = _setup(client, db_session)
    data = _zip(
        {
            "compose.yaml": b"services:\n  web:\n    image: nginx:1.27\n",
            "nginx/nginx.conf": NGINX_CONF,
            "logo.png": b"\x89PNG\r\n\x1a\n\0\0",
            ".env": b"TOKEN=abc\n",
        }
    )
    response = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/stacks/import",
        headers=headers,
        files={"file": ("stack.zip", data, "application/zip")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["compose_file"] == "compose.yaml" and "nginx:1.27" in body["compose"]
    by_path = {item["path"]: item for item in body["files"]}
    assert by_path["nginx/nginx.conf"]["text"] == NGINX_CONF.decode()
    assert by_path["logo.png"]["text"] is None
    assert base64.b64decode(by_path["logo.png"]["content_base64"]) == b"\x89PNG\r\n\x1a\n\0\0"
    assert body["env_files"] == [{"path": ".env", "values": {"TOKEN": "abc"}}]
    assert object_storage.objects == {}

    bad = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/stacks/import",
        headers=headers,
        files={"file": ("stack.zip", _zip({"../compose.yaml": b"x"}), "application/zip")},
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_stack_bundle"


@pytest.mark.usefixtures("stacks")
def test_a_stack_without_files_is_still_a_plain_compose_file(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    plain: dict[str, Any] = {"name": "plain", "services": [{"name": "web", "image": "nginx:1.27"}]}
    artifact = _save(client, org.id, headers, plain).json()["artifact"]
    assert artifact["file_name"] == "compose.yaml" and "files" not in artifact["spec"]
    listed = client.get(f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/stack-files", headers=headers)
    assert listed.status_code == 200 and listed.json() == {"files": []}
