"""Answers as server-sent events."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from unittest.mock import Mock

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.assistant import stream as stream_module
from app.assistant.stream import AnswerStream
from app.core.exceptions import AppError
from tests.assistant.fakes import Chat, ScriptedChatModel, call, text


def _events(response) -> list[tuple[str, dict]]:
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in response.text.split("\n\n"):
        if block.startswith("event: "):
            name, data = block.split("\n")
            events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def _send(chat: Chat, *replies) -> object:
    ScriptedChatModel(*replies).install(chat.client)
    url = f"{chat.base}/{chat.id}/messages?stream=1"
    return chat.client.post(url, headers=chat.headers, json={"content": "How many?"})


def test_text_tools_and_the_result(chat: Chat) -> None:
    response = _send(chat, call("fleet_summary"), text("You have\n\n2 devices."))
    assert response.status_code == 200 and response.headers["x-accel-buffering"] == "no"
    events = _events(response)
    assert events[0] == ("tool", {"name": "fleet_summary", "change": False})
    assert "".join(data["text"] for name, data in events if name == "text") == "You have\n\n2 devices."
    assert [name for name, _ in events][-1] == "done"
    assert events[-1][1]["messages"] == chat.messages()
    assert chat.messages()[-1]["content"] == "You have\n\n2 devices."


def test_proposals_are_marked(chat: Chat) -> None:
    arguments = {"name": "Berlin"}
    events = _events(_send(chat, call("create_device_group", arguments), text("Please confirm.")))
    assert events[0] == ("tool", {"name": "create_device_group", "change": True})
    assert events[-1][1]["messages"][-1]["actions"][0]["status"] == "pending"


def test_text_before_an_unknown_tool_is_dropped(chat: Chat) -> None:
    lost = replace(call("no_such_tool"), content="Let me check.")
    events = _events(_send(chat, lost, text("Twelve.")))
    assert ("tool", {"name": None, "change": False}) in events
    after = events[events.index(("tool", {"name": None, "change": False})) :]
    assert [data["text"] for name, data in after if name == "text"] == ["Twelve."]


def test_failing_before_the_first_event_is_an_ordinary_error(chat: Chat) -> None:
    response = _send(chat, AppError("assistant_provider_auth", "Refused.", status_code=424))
    assert response.status_code == 424 and response.json()["error"]["code"] == "assistant_provider_auth"
    assert chat.messages() == []


def test_failing_later_is_an_event(chat: Chat) -> None:
    response = _send(chat, call("fleet_summary"), AppError("assistant_provider_error", "Broken.", status_code=424))
    assert _events(response)[-1] == (
        "error",
        {"code": "assistant_provider_error", "message": "Broken.", "status": 424},
    )
    assert chat.messages() == []


class _Result(BaseModel):
    ok: bool = True


def test_unexpected_errors_are_counted_and_not_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()

    def broken(on_event):
        on_event("text", {"text": "a"})
        raise RuntimeError("secret detail")

    app.get("/")(lambda: AnswerStream(broken))
    counter = Mock()
    monkeypatch.setattr(stream_module, "UNHANDLED_EXCEPTIONS", counter)
    response = TestClient(app).get("/")
    counter.inc.assert_called_once()
    assert _events(response)[-1][1]["code"] == "internal_error" and "secret" not in response.text


def test_pings_while_it_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_module, "PING_SECONDS", 0.02)
    app = FastAPI()

    def slow(on_event):
        on_event("text", {"text": "a"})
        threading.Event().wait(0.2)
        return _Result()

    app.get("/")(lambda: AnswerStream(slow))
    response = TestClient(app).get("/")
    assert ": waiting" in response.text and _events(response)[-1] == ("done", {"ok": True})


def test_the_answer_is_finished_when_the_client_leaves() -> None:
    finished = []

    def answer(on_event):
        on_event("text", {"text": "a"})
        threading.Event().wait(0.1)
        on_event("text", {"text": "b"})
        finished.append(True)
        return _Result()

    async def run() -> None:
        async def send(message) -> None:
            if message["type"] == "http.response.body":
                raise OSError("gone")

        async def receive():
            await anyio.sleep_forever()

        scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "method": "GET", "headers": []}
        with pytest.raises(Exception):  # noqa: B017 - Starlette's own way to say so
            await AnswerStream(answer)(scope, receive, send)
        # Not before the answer is stored: the request's database session closes after this.
        assert finished == [True]

    anyio.run(run)
