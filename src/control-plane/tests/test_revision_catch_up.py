"""A device that applied a newer revision than the server remembers gets the Deploy signed again past it.

The server's count can be behind the device's when the device was removed and enrolled again or
the database was restored: the device then refuses the Deploy as a replayed older order.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deployments.models import DeploymentDevice
from app.deployments.software_models import DeviceSoftware
from tests.test_software_detail import KEY, _Device


def _software(d: _Device) -> DeviceSoftware:
    d.db.expire_all()
    row = d.db.scalar(select(DeviceSoftware).where(DeviceSoftware.workload_key == KEY))
    assert row is not None
    return row


def _refuse(d: _Device, **fields) -> None:
    d.heartbeat(
        software_report=[
            {"workload_key": KEY, "sync_status": "failed", "progress_percent": 0, "health": "unhealthy", **fields}
        ]
    )


def _desired(d: _Device) -> dict:
    (item,) = d.client.get("/api/v1/agent/software", headers=d.agent).json()
    return item


def test_the_deploy_is_signed_again_past_the_devices_revision(client: TestClient, db_session: Session) -> None:
    d = _Device(client, db_session)
    current = _software(d).desired_revision
    _refuse(
        d,
        revision=current,
        applied_revision=current + 5,
        last_error=f"Desired revision {current} is older than applied revision {current + 5}; refusing rollback.",
    )
    row = _software(d)
    assert row.desired_revision == current + 6
    assert row.sync_status == "pending" and row.last_error is None
    assert row.desired_deployment_id is not None and str(row.desired_deployment_id) == d.deployment["id"]
    item = _desired(d)
    assert item["revision"] == current + 6 and item["deployment_id"] == d.deployment["id"]
    # Cancel still knows the Deploy owns the write.
    deploy_row = db_session.scalar(
        select(DeploymentDevice).where(DeploymentDevice.deployment_id == row.desired_deployment_id)
    )
    assert deploy_row is not None and deploy_row.desired_revision == current + 6


def test_an_agent_that_only_says_so_in_its_message(client: TestClient, db_session: Session) -> None:
    d = _Device(client, db_session)
    current = _software(d).desired_revision
    _refuse(d, last_error=f"Desired revision {current} is older than applied revision 6; refusing rollback.")
    assert _software(d).desired_revision == max(current, 6) + 1


def test_an_uninstall_the_device_remembers_is_counted_past(client: TestClient, db_session: Session) -> None:
    d = _Device(client, db_session)
    current = _software(d).desired_revision
    _refuse(
        d,
        revision=current,
        applied_revision=current + 2,
        health="unknown",
        last_error=f"Not installed: revision {current} is not newer than an uninstall that already ran on this "
        "device. Deploy it again to install it.",
    )
    assert _software(d).desired_revision == current + 3


def test_nothing_moves_for_other_reports(client: TestClient, db_session: Session) -> None:
    d = _Device(client, db_session)
    current = _software(d).desired_revision
    # About a revision the server already replaced.
    _refuse(d, revision=current - 1, applied_revision=current + 3, last_error="older")
    assert _software(d).desired_revision == current
    # The device is behind the server: an ordinary failure.
    _refuse(d, revision=current, applied_revision=current - 1, last_error="older")
    row = _software(d)
    assert row.desired_revision == current and row.sync_status == "failed"
    # Another failure that looks nothing like a refusal.
    _refuse(d, last_error="ExecStart failed: exit status 1")
    assert _software(d).desired_revision == current


def test_a_late_message_about_an_older_revision_moves_nothing(client: TestClient, db_session: Session) -> None:
    d = _Device(client, db_session)
    current = _software(d).desired_revision
    # An older agent refused current - 1 before the server wrote current.
    _refuse(
        d, last_error=f"Desired revision {current - 1} is older than applied revision {current}; refusing rollback."
    )
    assert _software(d).desired_revision == current
