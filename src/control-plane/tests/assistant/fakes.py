"""A chat model that answers from a script and remembers what it was asked."""

from __future__ import annotations

import copy
import json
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


class ScriptedChatModel:
    def __init__(self, *replies: ChatReply | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.providers: list[tuple[str, str, str]] = []

    def complete(self, *, messages, tools, max_tokens, timeout) -> ChatReply:
        self.requests.append(copy.deepcopy({"messages": messages, "tools": tools, "max_tokens": max_tokens}))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def install(self, client) -> ScriptedChatModel:
        def factory(base_url: str, api_key: str, model: str) -> ScriptedChatModel:
            self.providers.append((base_url, api_key, model))
            return self

        client.app.dependency_overrides[get_chat_model_factory] = lambda: factory
        return self
