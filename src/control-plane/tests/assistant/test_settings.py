"""Who may set the AI provider, and that its key never leaves the server."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assistant.models import AssistantSettings
from app.audit.models import AuditEvent
from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.secretbox import SecretBoxError, unseal
from app.tenancy.models import OrganizationRole
from tests.assistant.fakes import Chat, ScriptedChatModel, text
from tests.conftest import add_member, auth_header, create_user

KEY = "sk-test-0123456789abcdWXYZ"


def _url(org, path: str = "settings") -> str:
    return f"/api/v1/organizations/{org.id}/assistant/{path}"


def _save(client: TestClient, org, headers, **body):
    response = client.put(_url(org), headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response


def test_off_until_a_key_is_saved(client: TestClient, org, owner) -> None:
    assert client.get(_url(org, "status"), headers=owner).json() == {
        "available": False,
        "connected": None,
        "can_manage": True,
    }
    body = client.get(_url(org), headers=owner).json()
    assert (body["enabled"], body["api_key_set"], body["default_model"]) == (False, False, "gpt-4o-mini")

    assert _save(client, org, owner, api_key=KEY).json()["available"] is True
    assert client.get(_url(org, "status"), headers=owner).json()["available"] is True

    assert _save(client, org, owner, enabled=False).json()["available"] is False
    assert client.get(_url(org), headers=owner).json()["api_key_set"] is True


def test_status_tells_whether_the_provider_answers(client: TestClient, org, owner) -> None:
    def connected():
        return client.get(_url(org, "status"), headers=owner).json()["connected"]

    def check(reply, **body):
        ScriptedChatModel(reply).install(client)
        client.post(_url(org, "settings/test"), headers=owner, json=body)
        return connected()

    refused = AppError("assistant_provider_auth", "Key refused.", status_code=502)
    updated_at = _save(client, org, owner, api_key=KEY).json()["updated_at"]
    assert connected() is None
    # Settings that are only typed say nothing about the saved ones.
    assert check(text("OK"), api_key="sk-another-0123456789") is None
    assert check(text("OK"), model="gpt-4.1") is None
    assert check(text("OK")) is True
    assert check(refused) is False
    assert client.get(_url(org), headers=owner).json()["updated_at"] == updated_at

    # Questions keep it current.
    Chat(client, org, owner).ask("Hi", text("Hello"))
    assert connected() is True
    ScriptedChatModel(refused).install(client)
    assert Chat(client, org, owner).send("Hi").status_code == 502
    assert connected() is False

    assert check(text("OK")) is True
    _save(client, org, owner, daily_token_budget=5)
    assert connected() is True
    _save(client, org, owner, model="gpt-4.1")
    assert connected() is None
    check(text("OK"), model="gpt-4.1")
    _save(client, org, owner, enabled=False)
    assert connected() is None


def test_key_is_sealed_and_never_returned(client: TestClient, db_session: Session, org, owner) -> None:
    saved = _save(client, org, owner, api_key=KEY)
    read = client.get(_url(org), headers=owner)
    for response in (saved, read):
        assert KEY not in response.text
        assert response.json()["api_key_last4"] == "WXYZ"

    row = db_session.get(AssistantSettings, org.id)
    assert KEY.encode() not in row.api_key_sealed
    assert unseal(get_settings(), row.api_key_sealed, context=f"assistant-key:{org.id}") == KEY
    with pytest.raises(SecretBoxError):
        unseal(get_settings(), row.api_key_sealed, context="assistant-key:another-organization")

    events = db_session.scalars(select(AuditEvent).where(AuditEvent.action == "assistant.settings.update")).all()
    assert [event.metadata_["changed"] for event in events] == [["api_key"]]
    assert KEY not in str(events[0].metadata_) and "WXYZ" not in str(events[0].metadata_)


def test_invalid_key_is_not_echoed(client: TestClient, org, owner) -> None:
    response = client.put(_url(org), headers=owner, json={"api_key": "secret\nInjected: header"})
    assert response.status_code == 422
    assert "Injected" not in response.text


def test_short_key_shows_no_part_of_it(client: TestClient, org, owner) -> None:
    assert _save(client, org, owner, api_key="short").json()["api_key_last4"] is None


def test_other_fields_keep_the_key_and_it_can_be_removed(client: TestClient, org, owner) -> None:
    _save(client, org, owner, api_key=KEY)
    body = _save(client, org, owner, model="gpt-4.1-mini", daily_token_budget=5000).json()
    assert (body["model"], body["daily_token_budget"], body["api_key_last4"]) == ("gpt-4.1-mini", 5000, "WXYZ")
    body = _save(client, org, owner, model=None, daily_token_budget=None, clear_api_key=True).json()
    assert (body["model"], body["daily_token_budget"], body["api_key_set"]) == (None, None, False)
    assert body["available"] is False


def test_saved_key_is_not_sent_to_another_server(client: TestClient, org, owner) -> None:
    """An admin who cannot read the key must not get it by pointing the URL at their own server."""
    model = ScriptedChatModel(text("OK"), text("OK")).install(client)
    _save(client, org, owner, api_key=KEY)

    refused = client.put(_url(org), headers=owner, json={"base_url": "https://evil.example.com/v1"})
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "assistant_key_required"
    test = client.post(_url(org, "settings/test"), headers=owner, json={"base_url": "https://evil.example.com/v1"})
    assert test.json()["ok"] is False
    assert model.providers == []

    _save(client, org, owner, base_url="https://openrouter.ai/api/v1", api_key="another-key-123456")
    # The same server on another path is fine.
    _save(client, org, owner, base_url="https://openrouter.ai/api/v2")


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com/v1",
        "https://127.0.0.1/v1",
        "https://169.254.169.254/latest",
        "https://10.0.0.5/v1",
        "https://[::1]/v1",
        "https://[::ffff:10.0.0.5]/v1",
        "https://[64:ff9b::a00:5]/v1",
        "https://[::10.0.0.5]/v1",
        "https://[fec0::1]/v1",
        "https://[2002:a00:5::]/v1",
        "https://api..example.com/v1",
        "https://example.com/é",
        "https://exa mple.com/v1",
        "https://user:pass@example.com/v1",
        "https://example.com/v1?x=1",
        "ftp://example.com",
        "not a url",
        "https://example.com:port/v1",
    ],
)
def test_unsafe_base_urls_are_refused(client: TestClient, org, owner, url: str) -> None:
    response = client.put(_url(org), headers=owner, json={"base_url": url, "api_key": KEY})
    assert response.status_code == 422, response.text


def test_operator_can_allow_a_private_host(client: TestClient, org, owner, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "assistant_allowed_private_hosts", "ollama.internal, 10.0.0.5")
    # A local server may need no key.
    assert _save(client, org, owner, base_url="http://ollama.internal:11434/v1/").json()["available"] is True
    assert _save(client, org, owner, base_url="http://10.0.0.5:11434/v1").json()["available"] is True
    assert client.put(_url(org), headers=owner, json={"base_url": "http://10.0.0.6/v1"}).status_code == 422


def test_removing_the_key_of_a_hosted_provider_turns_it_off(client: TestClient, org, owner) -> None:
    _save(client, org, owner, base_url="https://openrouter.ai/api/v1", api_key=KEY)
    assert _save(client, org, owner, clear_api_key=True).json()["available"] is False


def test_provider_test_uses_typed_then_saved_settings(client: TestClient, org, owner) -> None:
    model = ScriptedChatModel(
        text("OK"), AppError("assistant_provider_auth", "The AI provider refused the API key.", status_code=424)
    ).install(client)
    typed = client.post(_url(org, "settings/test"), headers=owner, json={"api_key": KEY, "model": "m1"})
    assert typed.json() == {"ok": True, "error": None}
    assert client.get(_url(org), headers=owner).json()["api_key_set"] is False  # nothing stored

    _save(client, org, owner, api_key=KEY)
    failed = client.post(_url(org, "settings/test"), headers=owner, json={})
    assert failed.json() == {"ok": False, "error": "The AI provider refused the API key."}
    assert model.providers == [
        ("https://api.openai.com/v1", KEY, "m1"),
        ("https://api.openai.com/v1", KEY, "gpt-4o-mini"),
    ]


@pytest.mark.parametrize(
    ("role", "can_manage"),
    [
        (OrganizationRole.ADMIN, True),
        (OrganizationRole.OPERATOR, False),
        (OrganizationRole.DEVELOPER, False),
        (OrganizationRole.VIEWER, False),
    ],
)
def test_every_role_may_use_it_but_only_admins_manage(
    client: TestClient, db_session: Session, org, role: OrganizationRole, can_manage: bool
) -> None:
    add_member(db_session, org, create_user(db_session, email="member@example.com"), role)
    headers = auth_header(client, "member@example.com")
    status = client.get(_url(org, "status"), headers=headers)
    assert status.status_code == 200
    assert status.json()["can_manage"] is can_manage
    expected = 200 if can_manage else 403
    assert client.get(_url(org), headers=headers).status_code == expected
    assert client.put(_url(org), headers=headers, json={"api_key": KEY}).status_code == expected
    ScriptedChatModel(text("OK")).install(client)
    assert client.post(_url(org, "settings/test"), headers=headers, json={}).status_code == expected


def test_outsiders_see_nothing(client: TestClient, db_session: Session, org) -> None:
    create_user(db_session, email="stranger@example.com")
    headers = auth_header(client, "stranger@example.com")
    assert client.get(_url(org, "status"), headers=headers).status_code == 404
    assert client.get(_url(org), headers=headers).status_code == 404
