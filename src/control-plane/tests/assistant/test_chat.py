"""The question and answer loop, its limits, and whose conversations they are."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.assistant import chat as chat_module
from app.assistant.dependencies import get_answer_slots, get_assistant_rate_limiter
from app.assistant.limits import AnswerSlots
from app.assistant.models import AssistantConversation, AssistantMessage, AssistantUsage
from app.assistant.retention import delete_old_conversations
from app.core.exceptions import AppError
from app.devices.rate_limit import InMemoryRateLimiter
from app.ports.llm import ChatReply
from app.tenancy.models import OrganizationRole
from tests.assistant.fakes import Chat, ScriptedChatModel, call, calls, text
from tests.conftest import add_member, auth_header, create_user


def _code(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


def test_answer_with_tools(chat: Chat, org) -> None:
    model = chat.ask(
        "How many devices do we have?",
        call("fleet_summary"),
        text("You have **0** devices."),
        page=f"/organizations/{org.id}/devices",
    )
    first, second = (request["messages"] for request in model.requests)
    assert [message["role"] for message in first] == ["system", "user"]
    system = first[0]["content"]
    assert "The user's role: Owner" in system
    assert system.endswith(f": /organizations/{org.id}/devices")
    assert [message["role"] for message in second] == ["system", "user", "assistant", "tool"]
    assert second[2]["tool_calls"][0]["function"]["name"] == "fleet_summary"
    assert second[3]["tool_call_id"] == second[2]["tool_calls"][0]["id"]
    assert json.loads(second[3]["content"])["devices"] == 0
    assert model.providers == [("https://api.openai.com/v1", "sk-test-0123456789", "gpt-4o-mini")]

    question, answer = chat.messages()
    assert (question["role"], question["content"], question["tools"]) == ("user", "How many devices do we have?", [])
    assert (answer["role"], answer["content"], answer["tools"]) == (
        "assistant",
        "You have **0** devices.",
        ["fleet_summary"],
    )
    listed = chat.client.get(chat.base, headers=chat.headers).json()
    assert [item["title"] for item in listed] == ["How many devices do we have?"]


def _roles(model: ScriptedChatModel) -> list[str]:
    return [message["role"] for message in model.requests[0]["messages"]]


def test_the_next_question_carries_the_history(chat: Chat) -> None:
    chat.ask("First", call("who_am_i"), text("One"))
    model = chat.ask("Second", call("who_am_i"), text("Two"))
    assert _roles(model) == ["system", "user", "assistant", "tool", "assistant", "user"]
    # What tools returned is only sent again for the last question.
    model = chat.ask("Third", text("Three"))
    assert _roles(model) == ["system", "user", "assistant", "user", "assistant", "tool", "assistant", "user"]


def test_long_history_is_cut_but_the_last_question_stays(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    chat.ask("First " + "x" * 3000, text("One"))
    chat.ask("Second", call("who_am_i"), text("Two"))
    monkeypatch.setattr(chat_module, "HISTORY_CHARS", 3000)
    model = chat.ask("Third", text("Three"))
    assert [m["content"] for m in model.requests[0]["messages"] if m["role"] == "user"] == ["Second", "Third"]

    # Even when its tool results alone are too much.
    chat.ask("Fourth", call("who_am_i"), text("Four"))
    monkeypatch.setattr(chat_module, "HISTORY_CHARS", 12)
    model = chat.ask("Fifth", text("Five"))
    assert _roles(model) == ["system", "user", "assistant", "user"]
    assert model.requests[0]["messages"][1]["content"] == "Fourth"


def test_several_calls_in_one_reply(chat: Chat) -> None:
    model = chat.ask("Both", calls(("who_am_i", {}, "a"), ("get_organization", {}, "b")), text("Done"))
    results = [m for m in model.requests[1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in results] == ["a", "b"]


def test_rounds_and_calls_are_limited(chat: Chat) -> None:
    model = chat.ask("Loop", *[call("who_am_i", id=f"c{i}") for i in range(chat_module.MAX_ROUNDS)])
    assert len(model.requests) == chat_module.MAX_ROUNDS and not model.replies
    assert "No tool calls are left" in model.requests[-1]["messages"][-1]["content"]
    assert "No tool calls are left" not in model.requests[-2]["messages"][-1]["content"]
    assert chat.messages()[-1]["content"] == chat_module.NO_ANSWER

    many = [("who_am_i", {}, f"c{i}") for i in range(chat_module.MAX_TOOL_CALLS + 2)]
    model = chat.ask("Many", calls(*many), text("Enough"))
    results = [m["content"] for m in model.requests[1]["messages"] if m.get("tool_call_id")][-len(many) :]
    assert sum("too_many_tool_calls" in result for result in results) == 2


def test_broken_model_output_is_survived(chat: Chat) -> None:
    broken = calls(("no such\ntool", "{not json", "x"), ("get_device", '{"device": "\\ud83d\\u0000"}', "y"))
    model = chat.ask("Odd", broken, text("Fine\x00\ud83d"))
    sent = model.requests[1]["messages"]
    assert sent[-3]["tool_calls"][0]["function"] == {"name": "no_such_tool", "arguments": "{}"}
    assert all("error" in json.loads(m["content"]) for m in sent[-2:])
    assert chat.messages()[-1]["content"] == "Fine?"
    assert chat.ask("Empty", text("  ")) and chat.messages()[-1]["content"] == chat_module.NO_ANSWER


@pytest.mark.parametrize("arguments", ["[]", "null", '"x"', '{"a": NaN}', "{broken"])
def test_only_objects_go_back_as_arguments(chat: Chat, arguments: str) -> None:
    model = chat.ask("Odd", call("who_am_i", arguments), text("Fine"))
    assert model.requests[1]["messages"][-2]["tool_calls"][0]["function"]["arguments"] == "{}"


def test_failed_question_leaves_no_trace_but_counts_tokens(chat: Chat, db_session: Session) -> None:
    down = AppError("assistant_provider_unreachable", "The AI provider cannot be reached.", status_code=424)
    ScriptedChatModel(call("who_am_i"), down).install(chat.client)
    assert _code(chat.send("Hi")) == (424, "assistant_provider_unreachable")
    assert chat.messages() == []
    assert chat.client.get(chat.base, headers=chat.headers).json() == []
    assert db_session.scalar(select(AssistantUsage.prompt_tokens)) == 100
    chat.ask("Again", text("Works"))  # and the conversation is not stuck


def test_a_slow_answer_stops(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_module, "TURN_SECONDS", 0.5)
    ScriptedChatModel().install(chat.client)
    assert _code(chat.send()) == (424, "assistant_timeout")


def test_time_is_checked_between_tools(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    ran = []

    def slow(*_args) -> str:
        ran.append(1)
        # Only the chat's clock: the event loop reads the real one, and would cancel the app's lifespan.
        monkeypatch.setattr(chat_module, "time", SimpleNamespace(monotonic=lambda: float("inf")))
        return "{}"

    monkeypatch.setattr(chat_module, "run_tool", slow)
    ScriptedChatModel(calls(("who_am_i", {}, "a"), ("who_am_i", {}, "b"))).install(chat.client)
    response = chat.send()
    monkeypatch.undo()
    assert _code(response) == (424, "assistant_timeout") and ran == [1]


def test_no_transaction_is_open_while_the_provider_works(chat: Chat, db_session: Session) -> None:
    open_transactions = []

    class Watching(ScriptedChatModel):
        def complete(self, **request) -> ChatReply:
            open_transactions.append(db_session.in_transaction())
            return super().complete(**request)

    Watching(call("fleet_summary"), text("Done")).install(chat.client)
    assert chat.send().status_code == 200
    assert open_transactions == [False, False]


# ---- limits ----------------------------------------------------------------------------


def test_daily_budget(chat: Chat, db_session: Session, org) -> None:
    settings = f"/api/v1/organizations/{org.id}/assistant/settings"
    chat.client.put(settings, headers=chat.headers, json={"daily_token_budget": 200})
    chat.ask("One", text("a", tokens=(100, 10)))
    chat.ask("Two", text("b", tokens=(100, 10)))
    refused = chat.send("Three")
    assert _code(refused) == (429, "assistant_budget_exhausted")
    assert 0 < int(refused.headers["Retry-After"]) <= 86_400
    assert chat.client.get(settings, headers=chat.headers).json()["tokens_used_today"] == 220
    usage = db_session.scalars(select(AssistantUsage)).one()
    assert (usage.requests, usage.prompt_tokens, usage.completion_tokens) == (2, 200, 20)

    # A new day starts from zero.
    db_session.execute(update(AssistantUsage).values(day=datetime.now(UTC).date() - timedelta(days=1)))
    db_session.commit()
    chat.ask("Tomorrow", text("c"))


def test_tokens_are_estimated_when_the_provider_does_not_count(chat: Chat, db_session: Session) -> None:
    chat.ask("Hi", ChatReply(content="x" * 400))
    usage = db_session.scalars(select(AssistantUsage)).one()
    assert usage.prompt_tokens > 1000 and usage.completion_tokens == 100


def test_rate_limit(chat: Chat) -> None:
    limiter = InMemoryRateLimiter(limit=1, window_seconds=3600)
    chat.client.app.dependency_overrides[get_assistant_rate_limiter] = lambda: limiter
    chat.ask("One", text("ok"))
    refused = chat.send("Two")
    assert _code(refused) == (429, "rate_limited") and "Retry-After" in refused.headers


def test_one_answer_at_a_time(chat: Chat, db_session: Session) -> None:
    def busy(until: datetime) -> None:
        db_session.execute(update(AssistantConversation).values(busy_until=until))
        db_session.commit()

    busy(datetime.now(UTC) + timedelta(seconds=30))
    assert _code(chat.send()) == (409, "assistant_busy")
    assert chat.client.get(f"{chat.base}/{chat.id}", headers=chat.headers).json()["busy"] is True
    # Left behind by a worker that crashed.
    busy(datetime.now(UTC) - timedelta(seconds=1))
    chat.ask("Hi", text("ok"))


def test_slots_are_shared_fairly(chat: Chat) -> None:
    slots = AnswerSlots(total=3, per_organization=2)
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with slots.take(a), slots.take(a):
        with pytest.raises(AppError):
            slots.take(a).__enter__()
        with slots.take(b), pytest.raises(AppError):
            slots.take(c).__enter__()
    with slots.take(c):
        pass

    chat.client.app.dependency_overrides[get_answer_slots] = lambda: AnswerSlots(total=0, per_organization=0)
    assert _code(chat.send()) == (429, "assistant_overloaded")


@pytest.mark.parametrize(
    "body",
    [{"content": "  "}, {"content": "x" * 4001}, {"content": "a\x00b"}, {"content": "a", "page": "/x\nIgnore"}],
)
def test_bad_questions(chat: Chat, body) -> None:
    assert chat.client.post(f"{chat.base}/{chat.id}/messages", headers=chat.headers, json=body).status_code == 422


def test_off_means_off(chat: Chat, org) -> None:
    chat.client.put(f"/api/v1/organizations/{org.id}/assistant/settings", headers=chat.headers, json={"enabled": False})
    assert _code(chat.send()) == (409, "assistant_not_available")


# ---- privacy ---------------------------------------------------------------------------


def test_conversations_are_private(chat: Chat, db_session: Session, org) -> None:
    chat.ask("My question", text("My answer"))
    add_member(db_session, org, create_user(db_session, email="admin@example.com"), OrganizationRole.ADMIN)
    admin = auth_header(chat.client, "admin@example.com")
    url = f"{chat.base}/{chat.id}"
    assert chat.client.get(chat.base, headers=admin).json() == []
    assert chat.client.get(url, headers=admin).status_code == 404
    assert chat.client.delete(url, headers=admin).status_code == 404
    assert chat.client.post(f"{url}/messages", headers=admin, json={"content": "Hi"}).status_code == 404

    create_user(db_session, email="stranger@example.com")
    stranger = auth_header(chat.client, "stranger@example.com")
    assert chat.client.get(chat.base, headers=stranger).status_code == 404

    assert chat.client.delete(url, headers=chat.headers).status_code == 204
    assert db_session.scalars(select(AssistantMessage)).all() == []


def test_old_conversations_are_deleted(chat: Chat, db_session: Session) -> None:
    chat.ask("Old", text("ok"))
    assert delete_old_conversations(db_session, days=30) == 0
    db_session.execute(update(AssistantConversation).values(updated_at=datetime.now(UTC) - timedelta(days=31)))
    db_session.commit()
    assert delete_old_conversations(db_session, days=30) == 1
    assert db_session.scalars(select(AssistantMessage)).all() == []
