"""Chat model port: one request to a language model that may answer or call tools.

The current adapter speaks the OpenAI chat completions API, which OpenAI, Azure,
OpenRouter, Ollama and vLLM all serve. Messages and tools use that API's shapes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ChatToolCall:
    id: str
    name: str
    # The JSON text the model wrote. It may be invalid: the caller parses and checks it.
    arguments: str


@dataclass(frozen=True)
class ChatReply:
    content: str
    tool_calls: list[ChatToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        timeout: float,
        on_text: Callable[[str], None] | None = None,
    ) -> ChatReply:
        """The whole reply. ``on_text`` gets its text in pieces while the model writes.

        Raises AppError with an ``assistant_provider_*`` code when the provider fails.
        """
        ...
