import hashlib
import time

import pytest
from sqlalchemy import select

from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact
from app.devices.models import Device, DeviceGroup, DeviceType
from app.devices.naming import match_device_type
from app.tenancy.models import Organization
from scripts.seed import ORG_SLUG, SEED_DEVICE_TYPES, _demo_artifacts, seed


def test_seed_creates_a_repeatable_demo_fleet(db_session, object_storage):
    seed(db_session, storage=object_storage)
    seed(db_session, storage=object_storage)

    organization = db_session.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
    assert organization is not None

    devices = db_session.execute(
        select(Device.name, DeviceType.slug, DeviceGroup.slug)
        .join(DeviceType, Device.device_type_id == DeviceType.id)
        .join(DeviceGroup, Device.device_group_id == DeviceGroup.id)
        .where(Device.organization_id == organization.id)
        .order_by(Device.name)
    ).all()
    assert [tuple(row) for row in devices] == [
        ("dev-orin-nano-01", "jetson-orin-nano-super", "dev"),
        ("dev-pi4-01", "raspberry-pi-4", "dev"),
        ("prod-nuc-01", "asus-nuc-16-pro", "prod"),
        ("prod-thor-01", "jetson-agx-thor", "prod"),
        ("staging-pi5-01", "raspberry-pi-5", "staging"),
    ]
    # Every seeded type and group has a device, and a second run adds none.
    for model, count in ((DeviceType, 5), (DeviceGroup, 3)):
        assert len(db_session.scalars(select(model).where(model.organization_id == organization.id)).all()) == count

    artifacts = db_session.scalars(
        select(Artifact)
        .where(Artifact.organization_id == organization.id)
        .order_by(Artifact.kind, Artifact.name, Artifact.version)
    ).all()
    assert [(row.kind, row.name, row.version) for row in artifacts] == [
        (ArtifactKind.DOCKER, "seed-docker", "1.0.0-fail"),
        (ArtifactKind.DOCKER, "seed-docker", "1.0.0-ok"),
        (ArtifactKind.DOCKER_COMPOSE, "seed-compose", "1.0.0-fail"),
        (ArtifactKind.DOCKER_COMPOSE, "seed-compose", "1.0.0-ok"),
        (ArtifactKind.SYSTEMD, "seed-systemd", "1.0.0-fail"),
        (ArtifactKind.SYSTEMD, "seed-systemd", "1.0.0-ok"),
    ]
    assert {row.spec["unit_name"] for row in artifacts if row.kind == ArtifactKind.SYSTEMD} == {"seed-systemd.service"}
    assert {row.spec["container_name"] for row in artifacts if row.kind == ArtifactKind.DOCKER} == {"seed-nginx"}
    assert {row.spec["project_name"] for row in artifacts if row.kind == ArtifactKind.DOCKER_COMPOSE} == {
        "seed-compose"
    }
    images = [row for row in artifacts if row.source == ArtifactSource.EXTERNAL_IMAGE]
    assert sorted(row.image_ref for row in images) == ["busybox:1.36", "nginx:alpine"]
    assert len(object_storage.objects) == 4


@pytest.mark.parametrize(
    ("reported", "slug"),
    [
        ("Raspberry Pi 4 Model B Rev 1.5", "raspberry-pi-4"),
        ("Raspberry Pi 5 Model B Rev 1.1", "raspberry-pi-5"),
        ("NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super", "jetson-orin-nano-super"),
        ("NVIDIA Jetson AGX Thor Developer Kit", "jetson-agx-thor"),
        ("NVIDIA Jetson Thor Developer Kit", "jetson-agx-thor"),
        ("NVIDIA Jetson AGX Orin Developer Kit", None),
    ],
)
def test_seeded_device_types_fit_the_models_boards_report(reported: str, slug: str | None):
    types = [
        DeviceType(**{key: item[key] for key in ("name", "slug", "manufacturer", "model")})
        for item in SEED_DEVICE_TYPES
    ]
    matched = match_device_type(reported, types)
    assert (matched.slug if matched else None) == slug


def test_seed_restores_missing_artifact_bytes(db_session, object_storage):
    seed(db_session, storage=object_storage)
    object_storage.objects.clear()
    seed(db_session, storage=object_storage)
    assert len(object_storage.objects) == 4


def test_seed_artifact_bytes_are_deterministic():
    first = [item.content for item in _demo_artifacts()]
    time.sleep(2.1)  # zip timestamps have 2-second resolution
    second = [item.content for item in _demo_artifacts()]
    assert first == second


def test_seed_repairs_artifact_checksum_drift(db_session, object_storage):
    seed(db_session, storage=object_storage)
    artifact = db_session.scalar(
        select(Artifact).where(Artifact.name == "seed-compose", Artifact.version == "1.0.0-ok")
    )
    assert artifact is not None
    # Simulate an older non-deterministic seed: stored bytes differ from the DB checksum.
    object_storage.objects[artifact.storage_key] = (b"stale zip bytes", "application/zip")
    artifact.checksum_sha256 = "0" * 64
    db_session.flush()

    seed(db_session, storage=object_storage)

    db_session.refresh(artifact)
    content, _ = object_storage.objects[artifact.storage_key]
    assert hashlib.sha256(content).hexdigest() == artifact.checksum_sha256
    assert artifact.size_bytes == len(content)


def test_seed_skips_file_artifacts_when_storage_is_offline(db_session, object_storage):
    object_storage.fail_puts = True
    seed(db_session, storage=object_storage)

    organization = db_session.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
    assert organization is not None
    sources = db_session.scalars(select(Artifact.source).where(Artifact.organization_id == organization.id)).all()
    assert sources == [ArtifactSource.EXTERNAL_IMAGE, ArtifactSource.EXTERNAL_IMAGE]


def test_seed_leaves_a_user_artifact_with_a_seed_name_alone(db_session, object_storage):
    seed(db_session, storage=object_storage)
    artifact = db_session.scalar(
        select(Artifact).where(Artifact.name == "seed-compose", Artifact.version == "1.0.0-ok")
    )
    assert artifact is not None
    # Pretend a user uploaded it: no seed marker, their own bytes.
    artifact.metadata_ = {}
    object_storage.objects[artifact.storage_key] = (b"user bytes", "application/zip")
    artifact.checksum_sha256 = hashlib.sha256(b"user bytes").hexdigest()
    artifact.size_bytes = len(b"user bytes")
    db_session.flush()

    seed(db_session, storage=object_storage)

    db_session.refresh(artifact)
    assert object_storage.objects[artifact.storage_key][0] == b"user bytes"
    assert artifact.checksum_sha256 == hashlib.sha256(b"user bytes").hexdigest()


def test_seed_survives_a_failed_artifact_repair(db_session, object_storage):
    seed(db_session, storage=object_storage)
    object_storage.objects.clear()
    object_storage.fail_puts = True

    seed(db_session, storage=object_storage)

    assert object_storage.objects == {}
    assert db_session.scalar(select(Artifact).where(Artifact.name == "seed-compose")) is not None


def test_seed_keeps_a_compose_file_seeded_before_stacks(db_session, object_storage):
    seed(db_session, storage=object_storage)
    artifact = db_session.scalar(
        select(Artifact).where(Artifact.name == "seed-compose", Artifact.version == "1.0.0-ok")
    )
    assert artifact is not None
    # An older seed uploaded a Compose zip: project name, no services.
    artifact.spec = {"project_name": "seed-compose"}
    artifact.file_name, artifact.content_type = "seed-compose.zip", "application/zip"
    object_storage.objects[artifact.storage_key] = (b"legacy zip", "application/zip")
    artifact.checksum_sha256 = hashlib.sha256(b"legacy zip").hexdigest()
    db_session.flush()

    seed(db_session, storage=object_storage)

    db_session.refresh(artifact)
    assert object_storage.objects[artifact.storage_key][0] == b"legacy zip"
    assert artifact.checksum_sha256 == hashlib.sha256(b"legacy zip").hexdigest()
    assert (artifact.file_name, artifact.content_type) == ("seed-compose.zip", "application/zip")


def test_seed_makes_a_legacy_compose_demo_whose_file_is_gone_the_stack(db_session, object_storage):
    seed(db_session, storage=object_storage)
    artifact = db_session.scalar(
        select(Artifact).where(Artifact.name == "seed-compose", Artifact.version == "1.0.0-ok")
    )
    assert artifact is not None
    artifact.spec = {"project_name": "seed-compose"}
    artifact.file_name, artifact.content_type = "seed-compose.zip", "application/zip"
    del object_storage.objects[artifact.storage_key]
    db_session.flush()

    # The first try cannot store the file: the next run finishes the job.
    object_storage.fail_puts = True
    seed(db_session, storage=object_storage)
    object_storage.fail_puts = False
    seed(db_session, storage=object_storage)

    db_session.refresh(artifact)
    assert artifact.spec["services"][0]["name"] == "web"
    content, content_type = object_storage.objects[artifact.storage_key]
    assert b"nginx:alpine" in content and content_type == "application/yaml"
    assert hashlib.sha256(content).hexdigest() == artifact.checksum_sha256
    # Downloaded as the YAML it now is, not as the old zip.
    assert (artifact.file_name, artifact.content_type) == ("compose.yaml", "application/yaml")
