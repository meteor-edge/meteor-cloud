"""Data exports: destinations, exports, permissions, tenant isolation and the worker's internal API."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.exports.dependencies import get_export_worker_client
from app.exports.models import DataExport, ExportDestination
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user

INTERNAL = {"X-Export-Worker-Token": get_settings().export_worker_token}
SECRET = "s3cr3t-key-never-returned"


class FakeWorker:
    def __init__(self) -> None:
        self.configured = True
        self.ok = True
        self.calls: list[dict[str, Any]] = []

    def test_destination(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        return {"ok": self.ok, "error": None if self.ok else "AccessDenied: 403 from bucket"}


@pytest.fixture
def worker(client: TestClient):
    fake = FakeWorker()
    client.app.dependency_overrides[get_export_worker_client] = lambda: fake
    yield fake
    client.app.dependency_overrides.pop(get_export_worker_client, None)


def _org(client: TestClient, db_session: Session, email: str = "owner@example.com"):
    owner = create_user(db_session, email=email)
    org, _ = create_org_with_owner(db_session, owner)
    return org, auth_header(client, email)


def _destination(client: TestClient, org, headers, name: str = "lake", **extra) -> dict:
    body = {
        "name": name,
        "endpoint_url": "http://minio:9000/",
        "bucket": "analytics",
        "prefix": "/meteor/",
        "path_style": True,
        "access_key_id": "AKIAEXAMPLE",
        "secret_access_key": SECRET,
        **extra,
    }
    response = client.post(f"/api/v1/organizations/{org.id}/export-destinations", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _export(client: TestClient, org, headers, destination_id: str, name: str = "hourly", **extra) -> dict:
    response = client.post(
        f"/api/v1/organizations/{org.id}/exports",
        headers=headers,
        json={"name": name, "destination_id": destination_id, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _snapshot(client: TestClient) -> dict:
    response = client.get("/internal/exports/snapshot", headers=INTERNAL)
    assert response.status_code == 200, response.text
    return response.json()


def _audit_count(db_session: Session, action: str) -> int:
    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == action))


def test_destination_is_tested_saved_and_secret_never_returned(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    created = _destination(client, org, headers)
    assert created["endpoint_url"] == "http://minio:9000"
    assert created["prefix"] == "meteor"
    assert created["last_test_ok"] is True
    assert SECRET not in str(created)
    assert worker.calls[0]["organization_id"] == str(org.id)
    assert worker.calls[0]["destination"]["secret_access_key"] == SECRET

    listed = client.get(f"/api/v1/organizations/{org.id}/export-destinations", headers=headers)
    assert listed.status_code == 200 and SECRET not in listed.text
    row = db_session.get(ExportDestination, uuid.UUID(created["id"]))
    assert SECRET.encode() not in row.secret_sealed
    assert _audit_count(db_session, "export_destination.create") == 1


def test_destination_that_fails_its_test_is_not_saved(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    worker.ok = False
    response = client.post(
        f"/api/v1/organizations/{org.id}/export-destinations",
        headers=headers,
        json={
            "name": "lake",
            "endpoint_url": "https://s3.eu-central-1.amazonaws.com",
            "bucket": "analytics",
            "access_key_id": "AKIA",
            "secret_access_key": "x",
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "destination_test_failed"
    assert "403" in response.json()["error"]["message"]
    assert client.get(f"/api/v1/organizations/{org.id}/export-destinations", headers=headers).json() == []


def test_test_connection_before_saving(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    body = {"endpoint_url": "http://minio:9000", "bucket": "analytics", "access_key_id": "a", "secret_access_key": "b"}
    response = client.post(f"/api/v1/organizations/{org.id}/export-destinations/test", headers=headers, json=body)
    assert response.json() == {"ok": True, "error": None}
    worker.ok = False
    response = client.post(f"/api/v1/organizations/{org.id}/export-destinations/test", headers=headers, json=body)
    assert response.json()["ok"] is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("endpoint_url", "ftp://minio:9000"),
        ("endpoint_url", "https://user:pw@s3.example.com"),
        ("endpoint_url", "https://s3.example.com/bucket"),
        ("bucket", "Upper_Case"),
        ("bucket", "ab"),
        ("prefix", "a/../b"),
        ("region", "EU Central"),
    ],
)
def test_destination_validation(
    client: TestClient, db_session: Session, worker: FakeWorker, field: str, value: str
) -> None:
    org, headers = _org(client, db_session)
    body = {
        "name": "lake",
        "endpoint_url": "http://minio:9000",
        "bucket": "analytics",
        "access_key_id": "a",
        "secret_access_key": "b",
        field: value,
    }
    response = client.post(f"/api/v1/organizations/{org.id}/export-destinations", headers=headers, json=body)
    assert response.status_code == 422
    assert worker.calls == []


def test_update_destination_retests_and_keeps_the_secret(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    created = _destination(client, org, headers)
    url = f"/api/v1/organizations/{org.id}/export-destinations/{created['id']}"

    renamed = client.patch(url, headers=headers, json={"name": "data lake"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "data lake"
    assert len(worker.calls) == 1  # a rename does not touch the bucket

    moved = client.patch(url, headers=headers, json={"bucket": "other-bucket"})
    assert moved.status_code == 200 and moved.json()["bucket"] == "other-bucket"
    assert worker.calls[-1]["destination"]["secret_access_key"] == SECRET  # the stored key was used

    worker.ok = False
    refused = client.patch(url, headers=headers, json={"bucket": "broken-bucket"})
    assert refused.status_code == 422
    assert client.get(url, headers=headers).json()["bucket"] == "other-bucket"

    retest = client.post(f"{url}/test", headers=headers)
    assert retest.json()["ok"] is False
    assert client.get(url, headers=headers).json()["last_test_ok"] is False


def test_export_lifecycle(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"], streams=["sensors.**"], schedule="daily")
    assert export["state"] == "draft"
    assert export["streams"] == ["sensors.**"]
    base = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    assert _snapshot(client)["exports"] == []  # drafts do not run

    active = client.post(f"{base}/activate", headers=headers)
    assert active.status_code == 200 and active.json()["state"] == "active"
    snap = _snapshot(client)
    assert [e["id"] for e in snap["exports"]] == [export["id"]]
    assert snap["exports"][0]["destination"]["secret_access_key"] == SECRET
    assert snap["exports"][0]["destination"]["prefix"] == "meteor"

    paused = client.post(f"{base}/pause", headers=headers)
    assert paused.json()["state"] == "paused"
    assert _snapshot(client)["exports"] == []
    assert client.post(f"{base}/activate", headers=headers).json()["state"] == "active"

    assert client.delete(base, headers=headers).status_code == 204
    assert _snapshot(client)["exports"] == []
    for action in ("export.create", "export.activate", "export.pause", "export.delete"):
        assert _audit_count(db_session, action) >= 1


def test_activate_needs_a_tested_destination_and_a_worker(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"])
    worker.ok = False
    client.post(f"/api/v1/organizations/{org.id}/export-destinations/{destination['id']}/test", headers=headers)
    refused = client.post(f"/api/v1/organizations/{org.id}/exports/{export['id']}/activate", headers=headers)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "export_destination_untested"

    worker.ok = True
    client.post(f"/api/v1/organizations/{org.id}/export-destinations/{destination['id']}/test", headers=headers)
    worker.configured = False
    refused = client.post(f"/api/v1/organizations/{org.id}/exports/{export['id']}/activate", headers=headers)
    assert refused.status_code == 503


def test_export_create_validation(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    url = f"/api/v1/organizations/{org.id}/exports"
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    in_future = {"name": "x", "destination_id": destination["id"], "start_at": future}
    assert client.post(url, headers=headers, json=in_future).status_code == 422
    unknown_app = {"name": "x", "destination_id": destination["id"], "application_ids": [str(uuid.uuid4())]}
    response = client.post(url, headers=headers, json=unknown_app)
    assert response.status_code == 422 and response.json()["error"]["code"] == "unknown_application"
    bad_stream = {"name": "x", "destination_id": destination["id"], "streams": ["meteor.device.metrics"]}
    assert client.post(url, headers=headers, json=bad_stream).status_code == 422
    missing = {"name": "x", "destination_id": str(uuid.uuid4())}
    assert client.post(url, headers=headers, json=missing).status_code == 404

    backfill = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    created = _export(client, org, headers, destination["id"], start_at=backfill, activate=True)
    assert created["state"] == "active"
    assert created["start_at"].startswith(backfill[:10])


def test_destination_in_use_cannot_be_deleted(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"])
    url = f"/api/v1/organizations/{org.id}/export-destinations/{destination['id']}"
    assert client.delete(url, headers=headers).status_code == 409
    client.delete(f"/api/v1/organizations/{org.id}/exports/{export['id']}", headers=headers)
    assert client.delete(url, headers=headers).status_code == 204


def test_list_exports_for_one_application(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    app_a = client.post(
        f"/api/v1/organizations/{org.id}/applications", headers=headers, json={"slug": "app-a", "name": "A"}
    ).json()
    app_b = client.post(
        f"/api/v1/organizations/{org.id}/applications", headers=headers, json={"slug": "app-b", "name": "B"}
    ).json()
    destination = _destination(client, org, headers)
    _export(client, org, headers, destination["id"], name="everything")
    _export(client, org, headers, destination["id"], name="only-a", application_ids=[app_a["id"]])
    url = f"/api/v1/organizations/{org.id}/exports"
    names_a = [e["name"] for e in client.get(url, headers=headers, params={"application_id": app_a["id"]}).json()]
    names_b = [e["name"] for e in client.get(url, headers=headers, params={"application_id": app_b["id"]}).json()]
    assert names_a == ["everything", "only-a"]
    assert names_b == ["everything"]


def test_viewer_reads_but_cannot_manage(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"])
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, org, viewer, OrganizationRole.VIEWER)
    vh = auth_header(client, "viewer@example.com")
    assert client.get(f"/api/v1/organizations/{org.id}/exports", headers=vh).status_code == 200
    assert client.get(f"/api/v1/organizations/{org.id}/export-destinations", headers=vh).status_code == 200
    assert client.post(f"/api/v1/organizations/{org.id}/exports/{export['id']}/activate", headers=vh).status_code == 403
    response = client.post(
        f"/api/v1/organizations/{org.id}/export-destinations/test",
        headers=vh,
        json={"endpoint_url": "http://x:9000", "bucket": "abc", "access_key_id": "a", "secret_access_key": "b"},
    )
    assert response.status_code == 403
    delete_url = f"/api/v1/organizations/{org.id}/export-destinations/{destination['id']}"
    assert client.delete(delete_url, headers=vh).status_code == 403


def test_other_organizations_see_nothing(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org_a, headers_a = _org(client, db_session, "a@example.com")
    org_b, headers_b = _org(client, db_session, "b@example.com")
    destination = _destination(client, org_a, headers_a)
    export = _export(client, org_a, headers_a, destination["id"])
    # Org B's member addresses org A's rows through org B's URLs: not found, never another org's data.
    assert client.get(f"/api/v1/organizations/{org_b.id}/exports/{export['id']}", headers=headers_b).status_code == 404
    assert client.get(
        f"/api/v1/organizations/{org_b.id}/export-destinations/{destination['id']}", headers=headers_b
    ).status_code == 404
    assert client.post(
        f"/api/v1/organizations/{org_b.id}/exports",
        headers=headers_b,
        json={"name": "steal", "destination_id": destination["id"]},
    ).status_code == 404
    # And org A's URLs refuse org B's member.
    assert client.get(f"/api/v1/organizations/{org_a.id}/exports", headers=headers_b).status_code in {403, 404}


def test_worker_progress_and_failure(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"], activate=True)
    base = f"/internal/exports/{export['id']}"
    get_url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"

    failed = client.post(f"{base}/failure", headers=INTERNAL, json={"error": "NoSuchBucket"})
    assert failed.status_code == 204
    row = client.get(get_url, headers=headers).json()
    assert row["state"] == "failing" and row["last_error"] == "NoSuchBucket"
    assert [e["state"] for e in _snapshot(client)["exports"]] == ["failing"]  # still retried

    until = datetime(2026, 12, 21, 9, tzinfo=UTC)
    ok = client.post(
        f"{base}/progress",
        headers=INTERNAL,
        json={"exported_until": until.isoformat(), "rows": 120, "bytes": 4096, "files": 2},
    )
    assert ok.status_code == 204
    row = client.get(get_url, headers=headers).json()
    assert row["state"] == "active" and row["last_error"] is None
    assert row["rows_total"] == 120 and row["files_total"] == 2
    assert row["exported_until"].startswith("2026-12-21T09:00:00")

    # An older window (a re-export) never moves the watermark back.
    client.post(
        f"{base}/progress",
        headers=INTERNAL,
        json={"exported_until": (until - timedelta(hours=5)).isoformat(), "rows": 1, "bytes": 1, "files": 1},
    )
    assert client.get(get_url, headers=headers).json()["exported_until"].startswith("2026-12-21T09:00:00")
    # The same report again (the worker lost the answer) is not counted twice.
    again = {"exported_until": until.isoformat(), "rows": 120, "bytes": 4096, "files": 2}
    client.post(f"{base}/progress", headers=INTERNAL, json=again)
    assert client.get(get_url, headers=headers).json()["rows_total"] == 120
    assert _audit_count(db_session, "export.failing") == 1
    assert _audit_count(db_session, "export.recovered") == 1


def test_internal_routes_need_the_token(client: TestClient, db_session: Session) -> None:
    assert client.get("/internal/exports/snapshot").status_code == 401
    assert client.get("/internal/exports/snapshot", headers={"X-Export-Worker-Token": "wrong"}).status_code == 401
    # The token every data-plane service shares does not open the snapshot (it holds bucket keys).
    shared = {"X-Data-Plane-Internal-Token": get_settings().data_plane_internal_token}
    assert client.get("/internal/exports/snapshot", headers=shared).status_code == 401
    assert client.post(f"/internal/exports/{uuid.uuid4()}/failure", json={"error": "x"}).status_code == 401


def test_snapshot_etag(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    first = client.get("/internal/exports/snapshot", headers=INTERNAL)
    etag = first.headers["ETag"]
    again = client.get("/internal/exports/snapshot", headers={**INTERNAL, "If-None-Match": etag})
    assert again.status_code == 304
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    _export(client, org, headers, destination["id"], activate=True)
    changed = client.get("/internal/exports/snapshot", headers={**INTERNAL, "If-None-Match": etag})
    assert changed.status_code == 200


def test_capabilities(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    assert client.get(f"/api/v1/organizations/{org.id}/exports/capabilities", headers=headers).json() == {
        "available": True
    }
    worker.configured = False
    assert client.get(f"/api/v1/organizations/{org.id}/exports/capabilities", headers=headers).json() == {
        "available": False
    }


def test_worker_report_does_not_undo_a_pause(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"], activate=True)
    client.post(f"/api/v1/organizations/{org.id}/exports/{export['id']}/pause", headers=headers)
    client.post(f"/internal/exports/{export['id']}/failure", headers=INTERNAL, json={"error": "late report"})
    until = datetime(2026, 12, 21, 9, tzinfo=UTC).isoformat()
    progress = {"exported_until": until, "rows": 1, "bytes": 1, "files": 1}
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=progress)
    row = client.get(f"/api/v1/organizations/{org.id}/exports/{export['id']}", headers=headers).json()
    assert row["state"] == "paused"
    assert row["rows_total"] == 1
    assert row["last_error"] is None  # a late failure for a paused export is not kept


def test_progress_clears_an_old_error_on_an_active_export(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"], activate=True)
    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    client.post(f"/internal/exports/{export['id']}/failure", headers=INTERNAL, json={"error": "timeout"})
    client.post(f"{url}/pause", headers=headers)
    activated = client.post(f"{url}/activate", headers=headers).json()
    assert activated["state"] == "active" and activated["last_error"] is None
    row = db_session.get(DataExport, uuid.UUID(export["id"]))
    row.last_error = "left over"
    db_session.commit()
    until = datetime(2026, 12, 21, 9, tzinfo=UTC).isoformat()
    progress = {"exported_until": until, "rows": 1, "bytes": 1, "files": 1}
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=progress)
    assert client.get(url, headers=headers).json()["last_error"] is None


def test_names_of_only_spaces_are_refused(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    base = f"/api/v1/organizations/{org.id}"
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"])
    assert client.patch(f"{base}/exports/{export['id']}", headers=headers, json={"name": "   "}).status_code == 422
    dest_url = f"{base}/export-destinations/{destination['id']}"
    assert client.patch(dest_url, headers=headers, json={"name": " "}).status_code == 422
    renamed = client.patch(f"{base}/exports/{export['id']}", headers=headers, json={"name": "  daily  "})
    assert renamed.json()["name"] == "daily"


def test_running_export_cannot_move_to_an_untested_destination(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    good = _destination(client, org, headers, name="good")
    bad = _destination(client, org, headers, name="bad")
    worker.ok = False
    client.post(f"/api/v1/organizations/{org.id}/export-destinations/{bad['id']}/test", headers=headers)
    export = _export(client, org, headers, good["id"], activate=True)
    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    assert client.patch(url, headers=headers, json={"destination_id": bad["id"]}).status_code == 409
    client.post(f"{url}/pause", headers=headers)
    assert client.patch(url, headers=headers, json={"destination_id": bad["id"]}).status_code == 200


def test_unreadable_key_shows_the_export_as_failing(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"], activate=True)
    row = db_session.get(ExportDestination, uuid.UUID(destination["id"]))
    row.secret_sealed = b"\x01" + b"0" * 40  # as after SECRETS_ENCRYPTION_KEY changed
    paused = _export(client, org, headers, destination["id"], name="paused", activate=True)
    client.post(f"/api/v1/organizations/{org.id}/exports/{paused['id']}/pause", headers=headers)
    db_session.commit()
    assert _snapshot(client)["exports"] == []
    kept = client.get(f"/api/v1/organizations/{org.id}/exports/{paused['id']}", headers=headers).json()
    assert kept["state"] == "paused"
    # A late report of a window written before the key broke does not hide the error.
    late = {"exported_until": datetime(2026, 12, 21, 9, tzinfo=UTC).isoformat(), "rows": 1, "bytes": 1, "files": 1}
    client.post(f"/internal/exports/{export['id']}/failure", headers=INTERNAL, json={"error": "late"})
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=late)
    still = client.get(f"/api/v1/organizations/{org.id}/exports/{export['id']}", headers=headers).json()
    assert still["state"] == "failing" and "secret key" in still["last_error"]
    shown = client.get(f"/api/v1/organizations/{org.id}/exports/{export['id']}", headers=headers).json()
    assert shown["state"] == "failing" and "secret key" in shown["last_error"]
    dest = client.get(f"/api/v1/organizations/{org.id}/export-destinations/{destination['id']}", headers=headers)
    assert dest.json()["last_test_ok"] is False
    # Entering the key again lets the next good window bring it back.
    dest_url = f"/api/v1/organizations/{org.id}/export-destinations/{destination['id']}"
    assert client.patch(dest_url, headers=headers, json={"secret_access_key": "new-secret"}).status_code == 200
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=late)
    back = client.get(f"/api/v1/organizations/{org.id}/exports/{export['id']}", headers=headers).json()
    assert back["state"] == "active" and back["last_error"] is None


def test_deleting_an_application_narrows_or_pauses_exports(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    apps = [
        client.post(
            f"/api/v1/organizations/{org.id}/applications", headers=headers, json={"slug": slug, "name": slug}
        ).json()
        for slug in ("app-a", "app-b")
    ]
    destination = _destination(client, org, headers)
    both = _export(client, org, headers, destination["id"], name="both", application_ids=[a["id"] for a in apps])
    only_a = _export(client, org, headers, destination["id"], name="only-a", application_ids=[apps[0]["id"]])
    for export in (both, only_a):
        client.post(f"/api/v1/organizations/{org.id}/exports/{export['id']}/activate", headers=headers)
    deleted = client.delete(f"/api/v1/organizations/{org.id}/applications/{apps[0]['id']}", headers=headers)
    assert deleted.status_code == 204
    base = f"/api/v1/organizations/{org.id}/exports"
    narrowed = client.get(f"{base}/{both['id']}", headers=headers).json()
    assert narrowed["application_ids"] == [apps[1]["id"]] and narrowed["state"] == "active"
    paused = client.get(f"{base}/{only_a['id']}", headers=headers).json()
    assert paused["state"] == "paused" and "deleted" in paused["last_error"]
    # It cannot be switched back on while every application on it is gone.
    refused = client.post(f"{base}/{only_a['id']}/activate", headers=headers)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "export_applications_deleted"
    # Sending the stored list back (with the deleted id) is not refused.
    again = client.patch(f"{base}/{only_a['id']}", headers=headers, json={"application_ids": paused["application_ids"]})
    assert again.status_code == 200


def test_schedule_is_locked_once_files_are_written(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"], activate=True)
    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    assert client.patch(url, headers=headers, json={"schedule": "daily"}).json()["schedule"] == "daily"
    until = datetime(2026, 12, 22, tzinfo=UTC).isoformat()
    # A window with no rows writes no file, so the schedule can still change.
    empty = {"exported_until": until, "rows": 0, "bytes": 0, "files": 0}
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=empty)
    assert client.patch(url, headers=headers, json={"schedule": "hourly"}).status_code == 200
    nine = {"exported_until": datetime(2026, 12, 22, 9, tzinfo=UTC).isoformat(), "rows": 0, "bytes": 0, "files": 0}
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=nine)
    daily = client.patch(url, headers=headers, json={"schedule": "daily"}).json()
    assert daily["exported_until"].startswith("2026-12-22T00:00:00")  # whole days again
    next_day = datetime(2026, 12, 23, tzinfo=UTC).isoformat()
    progress = {"exported_until": next_day, "rows": 1, "bytes": 1, "files": 1}
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=progress)
    locked = client.patch(url, headers=headers, json={"schedule": "hourly"})
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "export_schedule_locked"
    assert client.patch(url, headers=headers, json={"schedule": "daily", "name": "same"}).status_code == 200



def test_reexport_moves_the_watermark_back_and_ignores_old_reports(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    start = datetime(2026, 12, 20, tzinfo=UTC)
    export = _export(client, org, headers, destination["id"], activate=True, start_at=start.isoformat())
    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    progress_url = f"/internal/exports/{export['id']}/progress"

    nothing = client.post(f"{url}/reexport", headers=headers, json={"from": start.isoformat()})
    assert nothing.status_code == 409 and nothing.json()["error"]["code"] == "export_nothing_to_reexport"

    until = datetime(2026, 12, 21, 9, tzinfo=UTC)
    first = {"exported_until": until.isoformat(), "rows": 5, "bytes": 1, "files": 1, "generation": 0}
    client.post(progress_url, headers=INTERNAL, json=first)
    early = client.post(f"{url}/reexport", headers=headers, json={"from": (start - timedelta(days=1)).isoformat()})
    assert early.status_code == 409 and early.json()["error"]["code"] == "export_before_start"

    # Not on an hour: starts at the hour that holds it (files are named per window).
    again = client.post(f"{url}/reexport", headers=headers, json={"from": "2026-12-21T02:30:00Z"})
    assert again.status_code == 200
    body = again.json()
    assert body["generation"] == 1 and body["exported_until"].startswith("2026-12-21T02:00:00")
    assert [e["generation"] for e in _snapshot(client)["exports"]] == [1]

    # A late report from before the re-export changes nothing; a current one moves on.
    stale = {"exported_until": until.isoformat(), "rows": 9, "bytes": 1, "files": 1, "generation": 0}
    assert client.post(progress_url, headers=INTERNAL, json=stale).status_code == 204
    row = client.get(url, headers=headers).json()
    assert row["exported_until"].startswith("2026-12-21T02:00:00") and row["rows_total"] == 5
    current = {"exported_until": "2026-12-21T03:00:00Z", "rows": 1, "bytes": 1, "files": 1, "generation": 1}
    client.post(progress_url, headers=INTERNAL, json=current)
    assert client.get(url, headers=headers).json()["exported_until"].startswith("2026-12-21T03:00:00")
    assert _audit_count(db_session, "export.reexport") == 1


def test_reexport_from_inside_the_first_window_is_allowed(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    start = datetime(2026, 12, 20, 2, 30, tzinfo=UTC)
    export = _export(client, org, headers, destination["id"], activate=True, start_at=start.isoformat())
    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    progress = {"exported_until": "2026-12-20T09:00:00Z", "rows": 1, "bytes": 1, "files": 1, "generation": 0}
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=progress)
    # 02:45 is after the start; the window holding it starts at 02:00, before it.
    again = client.post(f"{url}/reexport", headers=headers, json={"from": "2026-12-20T02:45:00Z"})
    assert again.status_code == 200 and again.json()["exported_until"].startswith("2026-12-20T02:00:00")
    early = client.post(f"{url}/reexport", headers=headers, json={"from": "2026-12-20T02:15:00Z"})
    assert early.status_code == 409 and early.json()["error"]["code"] == "export_before_start"


def test_editing_what_is_exported_ignores_windows_started_before(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    other = _destination(client, org, headers, name="other")
    export = _export(client, org, headers, destination["id"], activate=True)
    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    assert client.patch(url, headers=headers, json={"name": "renamed"}).json()["generation"] == 0
    moved = client.patch(url, headers=headers, json={"destination_id": other["id"]}).json()
    assert moved["generation"] == 1
    assert client.patch(url, headers=headers, json={"streams": ["sensors.*"]}).json()["generation"] == 2
    late = {"exported_until": "2026-12-21T03:00:00Z", "rows": 1, "bytes": 1, "files": 1, "generation": 1}
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=late)
    assert client.get(url, headers=headers).json()["files_total"] == 0


def test_unreadable_key_still_holds_retention(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    export = _export(client, org, headers, destination["id"], activate=True)
    row = db_session.get(ExportDestination, uuid.UUID(destination["id"]))
    row.secret_sealed = b"\x01" + b"0" * 40
    db_session.commit()
    snap = _snapshot(client)
    assert snap["exports"] == []
    assert [h["id"] for h in snap["holds"]] == [export["id"]]


def test_typed_columns_and_hashed_fields(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    columns = [
        {"name": "temp", "path": "temp", "type": "float64"},
        {"name": "email", "path": "user.email", "type": "string", "hash": True},
    ]
    export = _export(client, org, headers, destination["id"], columns=columns, include_data=False, activate=True)
    assert export["columns"][1] == {"name": "email", "path": "user.email", "type": "string", "hash": True}
    assert export["include_data"] is False
    worker_view = _snapshot(client)["exports"][0]
    assert worker_view["columns"] == export["columns"] and worker_view["include_data"] is False
    assert len(worker_view["hash_salt"]) == 32
    assert "hash_salt" not in export  # only the worker sees it

    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    changed = client.patch(url, headers=headers, json={"columns": columns[:1], "include_data": True}).json()
    assert [c["name"] for c in changed["columns"]] == ["temp"] and changed["include_data"] is True
    assert _snapshot(client)["exports"][0]["hash_salt"] == worker_view["hash_salt"]  # stable

    base = f"/api/v1/organizations/{org.id}/exports"
    for bad in (
        [{"name": "Temp", "path": "temp"}],
        [{"name": "t", "path": "a'b"}],
        [{"name": "t", "path": "a..b"}],
        [{"name": "t", "path": "a", "type": "decimal"}],
        [{"name": "t", "path": "a"}, {"name": "t", "path": "b"}],
        [{"name": "temp\n", "path": "temp"}],
        [{"name": "t", "path": "temp\n"}],
    ):
        body = {"name": "bad", "destination_id": destination["id"], "columns": bad}
        response = client.post(base, headers=headers, json=body)
        assert response.status_code == 422, bad


def test_hashed_columns_keep_the_raw_payload_out(client: TestClient, db_session: Session, worker: FakeWorker) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    hashed = [{"name": "email", "path": "user.email", "hash": True}]
    export = _export(client, org, headers, destination["id"], columns=hashed)
    assert export["include_data"] is False  # defaulted off
    base = f"/api/v1/organizations/{org.id}/exports"
    both = {"name": "both", "destination_id": destination["id"], "columns": hashed, "include_data": True}
    refused = client.post(base, headers=headers, json=both)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "export_hashed_with_payload"
    patched = client.patch(f"{base}/{export['id']}", headers=headers, json={"include_data": True})
    assert patched.status_code == 422


def test_csv_format_reaches_the_worker_and_locks_once_files_are_written(
    client: TestClient, db_session: Session, worker: FakeWorker
) -> None:
    org, headers = _org(client, db_session)
    destination = _destination(client, org, headers)
    default = _export(client, org, headers, destination["id"], name="parquet", activate=True)
    assert default["format"] == "parquet"
    export = _export(client, org, headers, destination["id"], name="csv", activate=True, format="csv")
    assert export["format"] == "csv"
    formats = {e["id"]: e["format"] for e in _snapshot(client)["exports"]}
    assert formats == {default["id"]: "parquet", export["id"]: "csv"}

    url = f"/api/v1/organizations/{org.id}/exports/{export['id']}"
    bad = client.patch(url, headers=headers, json={"format": "json"})
    assert bad.status_code == 422
    # No files yet: the format can still change, and windows already started are written again.
    switched = client.patch(url, headers=headers, json={"format": "parquet"}).json()
    assert switched["format"] == "parquet" and switched["generation"] == export["generation"] + 1
    progress = {"exported_until": "2026-12-21T03:00:00Z", "rows": 1, "bytes": 1, "files": 1}
    progress["generation"] = switched["generation"]
    client.post(f"/internal/exports/{export['id']}/progress", headers=INTERNAL, json=progress)
    locked = client.patch(url, headers=headers, json={"format": "csv"})
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "export_format_locked"
    assert client.patch(url, headers=headers, json={"format": "parquet"}).status_code == 200
