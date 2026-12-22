"""A chat model that answers from a script and remembers what it was asked."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from app.assistant.dependencies import get_chat_model_factory
from app.ports.llm import ChatReply, ChatToolCall


def text(content: str, *, tokens: tuple[int, int] = (100, 10)) -> ChatReply:
    return ChatReply(content=content, prompt_tokens=tokens[0], completion_tokens=tokens[1])


def call(name: str, arguments: dict[str, Any] | str | None = None, *, id: str = "call_1") -> ChatReply:
    return calls((name, arguments, id))


def calls(*items: tuple[str, dict[str, Any] | str | None, str]) -> ChatReply:
    return ChatReply(
        content="",
        tool_calls=[
            ChatToolCall(id=id_, name=name, arguments=args if isinstance(args, str) else json.dumps(args or {}))
            for name, args, id_ in items
        ],
        prompt_tokens=100,
        completion_tokens=10,
    )


def fields_of(card: dict[str, Any]) -> dict[str, str]:
    return {field["label"]: field["value"] for field in card["fields"]}


class ScriptedChatModel:
    def __init__(self, *replies: ChatReply | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.providers: list[tuple[str, str, str]] = []

    def complete(self, *, messages, tools, max_tokens, timeout, on_text=None) -> ChatReply:
        self.requests.append(copy.deepcopy({"messages": messages, "tools": tools, "max_tokens": max_tokens}))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if on_text:
            for piece in re.findall(r"\S+\s*", reply.content):
                on_text(piece)
        return reply

    def install(self, client) -> ScriptedChatModel:
        def factory(base_url: str, api_key: str, model: str) -> ScriptedChatModel:
            self.providers.append((base_url, api_key, model))
            return self

        client.app.dependency_overrides[get_chat_model_factory] = lambda: factory
        return self


class Chat:
    """One person's conversation with the assistant, over the API."""

    def __init__(self, client, org, headers) -> None:
        self.client, self.org, self.headers = client, org, headers
        self.base = f"/api/v1/organizations/{org.id}/assistant/conversations"
        created = client.post(self.base, headers=headers)
        assert created.status_code == 201, created.text
        self.id = created.json()["id"]

    def send(self, content: str = "Hello", **body: Any):
        return self.client.post(
            f"{self.base}/{self.id}/messages", headers=self.headers, json={"content": content, **body}
        )

    def ask(self, content: str, *replies: ChatReply | Exception, **body: Any) -> ScriptedChatModel:
        """Ask with these scripted replies; the model that was used, with what it was sent."""
        model = ScriptedChatModel(*replies).install(self.client)
        response = self.send(content, **body)
        assert response.status_code == 200, response.text
        return model

    def tool(self, name: str, arguments: dict[str, Any] | str | None = None) -> dict[str, Any]:
        """What the model gets back from one tool call."""
        model = self.ask("Question", call(name, arguments), text("Answer"))
        return json.loads(model.requests[-1]["messages"][-1]["content"])

    def messages(self) -> list[dict[str, Any]]:
        return self.client.get(f"{self.base}/{self.id}", headers=self.headers).json()["messages"]

    def propose(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The card that one tool call leads to."""
        result = self.tool(name, arguments)
        assert result.get("status") == "waiting_for_the_user_to_click_confirm", result
        return self.messages()[-1]["actions"][0]

    def decide(self, card: dict[str, Any], decision: str = "confirm"):
        return self.client.post(
            f"/api/v1/organizations/{self.org.id}/assistant/actions/{card['id']}/{decision}", headers=self.headers
        )

    def confirm(self, card: dict[str, Any]) -> dict[str, Any]:
        response = self.decide(card)
        assert response.status_code == 200, response.text
        return response.json()
