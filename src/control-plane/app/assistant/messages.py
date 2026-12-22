"""Stored messages: adding them, and their shape for the provider and for the console."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assistant.models import AssistantConversation, AssistantMessage
from app.assistant.schemas import ActionView, MessageView
from app.assistant.tools import ALL_TOOLS
from app.assistant.tools.base import WriteTool
from app.core.exceptions import NotFoundError

# Not a tool: how the model learns what became of a proposal.
ACTION_RESULT = "action_result"
# Shown as cards, not as something that was looked at.
_CHANGES = {tool.name for tool in ALL_TOOLS if isinstance(tool, WriteTool)}


def append_messages(
    session: Session, conversation_id: uuid.UUID, added: list[AssistantMessage]
) -> AssistantConversation:
    """Add messages at the end. The conversation row is locked, so that nobody takes the same numbers."""
    conversation = session.get(AssistantConversation, conversation_id, with_for_update=True, populate_existing=True)
    if conversation is None:
        raise NotFoundError("conversation_not_found", "This conversation was deleted.")
    last = session.scalar(
        select(func.max(AssistantMessage.seq)).where(AssistantMessage.conversation_id == conversation_id)
    )
    for seq, message in enumerate(added, start=(last or 0) + 1):
        message.id = uuid.uuid4()
        message.conversation_id = conversation_id
        message.seq = seq
        session.add(message)
    conversation.updated_at = datetime.now(UTC)
    return conversation


def size_of(rows: list[AssistantMessage]) -> int:
    return sum(len(row.content) + len(str(row.tool_calls or "")) for row in rows)


def to_wire(message: AssistantMessage) -> dict[str, Any]:
    """A stored message in the shape of the provider's API."""
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [
            {"id": call["id"], "type": "function", "function": {"name": call["name"], "arguments": call["arguments"]}}
            for call in message.tool_calls
        ]
    if message.tool_call_id:
        out["tool_call_id"] = message.tool_call_id
    return out


def to_views(messages: Iterable[AssistantMessage], actions: Mapping[str, ActionView]) -> list[MessageView]:
    """What the console shows: questions and answers, each answer with the tools it used."""
    views: list[MessageView] = []
    used: list[str] = []
    cards: list[ActionView] = []
    for message in messages:
        if message.tool_name == ACTION_RESULT:
            continue  # the card itself shows it
        if message.role == "tool":
            # Only a proposal can carry the id of one of this conversation's actions.
            card = actions.get(_action_id(message.content))
            if card is not None:
                cards.append(card)
        elif message.tool_calls:
            used += [call["name"] for call in message.tool_calls if call["name"] not in _CHANGES]
        elif message.role in ("user", "assistant"):
            views.append(
                MessageView(
                    id=message.id,
                    role=message.role,
                    content=message.content,
                    tools=list(dict.fromkeys(used)) if message.role == "assistant" else [],
                    actions=cards if message.role == "assistant" else [],
                    created_at=message.created_at,
                )
            )
            used, cards = [], []
    return views


def _action_id(content: str) -> str:
    if '"action_id"' not in content:
        return ""
    try:
        return str(json.loads(content).get("action_id"))
    except (ValueError, AttributeError):
        return ""
