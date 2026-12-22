from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.assistant.fakes import Chat
from tests.conftest import auth_header, create_org_with_owner, create_user


@pytest.fixture
def org(db_session: Session):
    return create_org_with_owner(db_session, create_user(db_session, email="owner@example.com"))[0]


@pytest.fixture
def owner(client: TestClient, org) -> dict[str, str]:
    return auth_header(client, "owner@example.com")


@pytest.fixture
def chat(client: TestClient, org, owner) -> Chat:
    """The owner's chat in an organization that has a provider key."""
    saved = client.put(
        f"/api/v1/organizations/{org.id}/assistant/settings", headers=owner, json={"api_key": "sk-test-0123456789"}
    )
    assert saved.status_code == 200, saved.text
    return Chat(client, org, owner)
