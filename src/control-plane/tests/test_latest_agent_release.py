"""The latest meteorcli version shown next to Agent update."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.device_actions import latest_release
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_device_actions import _device


@pytest.fixture
def release_server():
    """A release folder on localhost; ``state["body"]`` is the manifest it serves."""
    state: dict = {"body": json.dumps({"schema": 1, "version": "0.5.22"}).encode(), "hits": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            state["hits"] += 1
            if self.path != "/download/meteorcli-release.json" or state["body"] is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(state["body"])

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    latest_release.clear_cache()
    state["url"] = f"http://127.0.0.1:{server.server_port}/download"
    yield state
    server.shutdown()
    latest_release.clear_cache()


def test_reads_the_version_once_and_caches_it(release_server, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_release_url", release_server["url"])
    assert latest_release.latest_agent_version(settings) == "0.5.22"
    assert latest_release.latest_agent_version(settings) == "0.5.22"
    assert release_server["hits"] == 1


def test_unknown_when_missing_unreadable_or_off(release_server, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_release_url", "")
    assert latest_release.latest_agent_version(settings) is None

    monkeypatch.setattr(settings, "agent_release_url", release_server["url"])
    release_server["body"] = None
    assert latest_release.latest_agent_version(settings) is None

    latest_release.clear_cache()
    release_server["body"] = b'{"version": "not a version"}'
    assert latest_release.latest_agent_version(settings) is None


def test_actions_list_the_latest_version_for_who_may_update(
    client: TestClient, db_session: Session, release_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "agent_release_url", release_server["url"])
    org, headers, _agent, url = _device(client, db_session)
    assert client.get(url, headers=headers).json()["latest_agent_version"] == "0.5.22"

    add_member(db_session, org, create_user(db_session, email="operator@example.com"), OrganizationRole.OPERATOR)
    operator = client.get(url, headers=auth_header(client, "operator@example.com"))
    if operator.status_code == 200:
        assert operator.json()["latest_agent_version"] is None
