"""Conversations: ask, let the model use tools, answer."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.assistant.actions import new_action, to_view
from app.assistant.limits import AnswerSlots
from app.assistant.messages import ACTION_RESULT, append_messages, size_of, to_views, to_wire
from app.assistant.models import AssistantAction, AssistantConversation, AssistantMessage, AssistantUsage
from app.assistant.prompt import system_prompt
from app.assistant.schemas import (
    ActionView,
    ConversationDetail,
    ConversationSummary,
    MessageView,
    QuestionRequest,
)
from app.assistant.settings import USE, AssistantSettingsService
from app.assistant.tools import tools_for
from app.assistant.tools.base import (
    Proposal,
    ToolContext,
    ToolServices,
    WriteTool,
    clean,
    error,
    render,
    run_tool,
)
from app.authorization.service import AuthzService
from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.metrics import ASSISTANT_ANSWERS, ASSISTANT_TOKENS
from app.identity.models import User
from app.ports.llm import ChatModel, ChatReply, ChatToolCall

logger = logging.getLogger("app.assistant")

MAX_ROUNDS = 6  # requests to the provider per question
MAX_TOOL_CALLS = 10
# Reasoning models count their thinking here too. Only what is written costs money.
MAX_OUTPUT_TOKENS = 4096
TURN_SECONDS = 60.0
# Longer than a turn whose last tool waits for a slow data plane.
LOCK_SECONDS = 240.0
HISTORY_CHARS = 24_000
HISTORY_MESSAGES = 30
MAX_CONVERSATIONS_LISTED = 50

NO_ANSWER = "I could not find an answer. Try asking in a different way, or about one thing at a time."
_LAST_ROUND = " (No tool calls are left. Answer now with what you have, and say what is missing.)"


def _stored_call(call: ChatToolCall) -> dict[str, str]:
    """A call as it is kept and sent back. Providers refuse a history with broken names or arguments."""
    try:
        given = json.loads(clean(call.arguments))
        # Written again without NaN and Infinity, which are not JSON.
        arguments = json.dumps(given, allow_nan=False) if isinstance(given, dict) else "{}"
    except ValueError:
        arguments = "{}"
    return {
        "id": clean(call.id)[:200],
        "name": re.sub(r"[^A-Za-z0-9_-]", "_", call.name)[:64] or "unknown",
        "arguments": arguments,
    }


# Told what happens while an answer is made: ("text", {"text"}) and ("tool", {"name", "change"}).
OnEvent = Callable[[str, dict[str, Any]], None]


@dataclass(frozen=True)
class _Turn:
    """Plain values: reading them must not open a database connection while the provider works."""

    organization_id: uuid.UUID
    user_id: uuid.UUID
    model: ChatModel
    deadline: float
    on_event: OnEvent | None


def _time_left(turn: _Turn) -> float:
    left = turn.deadline - time.monotonic()
    if left < 1:
        raise AppError("assistant_timeout", "This took too long to answer. Try a smaller question.", status_code=424)
    return left


class ChatService:
    def __init__(
        self,
        session: Session,
        *,
        settings: Settings,
        provider: AssistantSettingsService,
        tools: ToolServices,
        slots: AnswerSlots,
    ) -> None:
        self.session = session
        self.settings = settings
        self.provider = provider
        self.tools = tools
        self.slots = slots
        self.authz = AuthzService(session)

    # ---- conversations --------------------------------------------------------

    def _membership(self, actor: User, organization_id: uuid.UUID) -> Any:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, USE)
        return membership

    def _conversation(self, actor: User, organization_id: uuid.UUID, conversation_id: uuid.UUID):
        """Private: anyone else's, an owner's view included, does not exist."""
        row = self.session.scalar(
            select(AssistantConversation).where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.organization_id == organization_id,
                AssistantConversation.user_id == actor.id,
            )
        )
        if row is None:
            raise NotFoundError("conversation_not_found", "This conversation does not exist, or was deleted.")
        return row

    def create(self, *, actor: User, organization_id: uuid.UUID) -> ConversationSummary:
        self._membership(actor, organization_id)
        row = AssistantConversation(organization_id=organization_id, user_id=actor.id, title="")
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return ConversationSummary.model_validate(row)

    def list(self, *, actor: User, organization_id: uuid.UUID) -> list[ConversationSummary]:
        self._membership(actor, organization_id)
        rows = self.session.scalars(
            select(AssistantConversation)
            .where(
                AssistantConversation.organization_id == organization_id,
                AssistantConversation.user_id == actor.id,
                AssistantConversation.title != "",  # nothing asked yet
            )
            .order_by(AssistantConversation.updated_at.desc())
            .limit(MAX_CONVERSATIONS_LISTED)
        )
        return [ConversationSummary.model_validate(row) for row in rows]

    def get(self, *, actor: User, organization_id: uuid.UUID, conversation_id: uuid.UUID) -> ConversationDetail:
        self._membership(actor, organization_id)
        row = self._conversation(actor, organization_id, conversation_id)
        messages = self.session.scalars(
            select(AssistantMessage).where(AssistantMessage.conversation_id == row.id).order_by(AssistantMessage.seq)
        )
        return ConversationDetail(
            **ConversationSummary.model_validate(row).model_dump(),
            busy=row.busy_until is not None and row.busy_until > datetime.now(UTC),
            messages=to_views(messages, self._cards(row.id)),
        )

    def _cards(self, conversation_id: uuid.UUID) -> dict[str, ActionView]:
        rows = self.session.scalars(select(AssistantAction).where(AssistantAction.conversation_id == conversation_id))
        return {str(row.id): to_view(row) for row in rows}

    def delete(self, *, actor: User, organization_id: uuid.UUID, conversation_id: uuid.UUID) -> None:
        self._membership(actor, organization_id)
        self.session.delete(self._conversation(actor, organization_id, conversation_id))
        self.session.commit()

    # ---- asking -----------------------------------------------------------------

    def ask(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        conversation_id: uuid.UUID,
        question: QuestionRequest,
        on_event: OnEvent | None = None,
    ) -> list[MessageView]:
        """Answer one question. Returns the new messages. A question that fails leaves none behind."""
        self._membership(actor, organization_id)
        self._conversation(actor, organization_id, conversation_id)
        chat = self.provider.for_chat(organization_id)
        turn = _Turn(organization_id, actor.id, chat, time.monotonic() + TURN_SECONDS, on_event)
        with self.slots.take(organization_id):
            busy_until = self._lock(conversation_id)
            try:
                added, actions = self._answer(actor, turn, conversation_id, question)
                conversation = append_messages(self.session, conversation_id, added)
                if not conversation.title:
                    conversation.title = " ".join(question.content.split())[:80]
                self.session.add_all(actions)
                views = to_views(added, {str(action.id): to_view(action) for action in actions})
                self.session.commit()
            except AppError:
                ASSISTANT_ANSWERS.labels(result="failed").inc()
                raise
            finally:
                self._unlock(conversation_id, busy_until)
        ASSISTANT_ANSWERS.labels(result="answered").inc()
        return views

    def _lock(self, conversation_id: uuid.UUID) -> datetime:
        now = datetime.now(UTC)
        busy_until = now + timedelta(seconds=LOCK_SECONDS)
        locked = self.session.execute(
            update(AssistantConversation)
            .where(
                AssistantConversation.id == conversation_id,
                or_(AssistantConversation.busy_until.is_(None), AssistantConversation.busy_until < now),
            )
            .values(busy_until=busy_until, updated_at=AssistantConversation.updated_at)
            .execution_options(synchronize_session=False)
        )
        self.session.commit()
        if not locked.rowcount:
            raise ConflictError("assistant_busy", "The previous question is still being answered.")
        return busy_until

    def _unlock(self, conversation_id: uuid.UUID, busy_until: datetime) -> None:
        self.session.rollback()
        # Only our own lock: after a very slow answer it may belong to someone else.
        self.session.execute(
            update(AssistantConversation)
            .where(AssistantConversation.id == conversation_id, AssistantConversation.busy_until == busy_until)
            .values(busy_until=None, updated_at=AssistantConversation.updated_at)
            .execution_options(synchronize_session=False)
        )
        self.session.commit()

    def _answer(
        self, actor: User, turn: _Turn, conversation_id: uuid.UUID, question: QuestionRequest
    ) -> tuple[list[AssistantMessage], list[AssistantAction]]:
        """The new messages and the changes proposed in them. Nothing is stored yet."""
        now = datetime.now(UTC)
        membership = self._membership(actor, turn.organization_id)
        tools = tools_for(self.authz.permission_ids_for_role(membership.role_id))
        specs = [tool.spec() for tool in tools.values()]
        context = ToolContext(actor=actor, organization_id=turn.organization_id, services=self.tools, now=now)
        added = [AssistantMessage(role="user", content=question.content, created_at=now)]
        messages = [
            {
                "role": "system",
                "content": system_prompt(
                    organization_id=turn.organization_id,
                    role=membership.role_ref.name,
                    all_devices=self.authz.scope_for(membership).mode == "organization",
                    page=question.page,
                    now=now,
                ),
            },
            *self._history(conversation_id),
            to_wire(added[0]),
        ]
        actions: list[AssistantAction] = []
        calls_left = MAX_TOOL_CALLS
        for round_ in range(1, MAX_ROUNDS + 1):
            reply = self._complete(turn, messages, specs)
            if not reply.tool_calls or round_ == MAX_ROUNDS:
                break
            stored = [_stored_call(call) for call in reply.tool_calls]
            step = [
                AssistantMessage(
                    role="assistant",
                    content=clean(reply.content),
                    tool_calls=stored,
                    created_at=datetime.now(UTC),
                )
            ]
            for call, kept in zip(reply.tool_calls, stored, strict=True):
                _time_left(turn)
                if turn.on_event:
                    # For a tool that does not run as well: it also says that the text so far was no answer.
                    tool = tools.get(call.name) if calls_left > 0 else None
                    turn.on_event("tool", {"name": tool and tool.name, "change": isinstance(tool, WriteTool)})
                if calls_left > 0:
                    result = run_tool(tools.get(call.name), call.arguments, context)
                    calls_left -= 1
                    if isinstance(result, Proposal):
                        action = new_action(
                            result,
                            tool=call.name,
                            organization_id=turn.organization_id,
                            user_id=turn.user_id,
                            conversation_id=conversation_id,
                        )
                        actions.append(action)
                        result = render(
                            {
                                "status": "waiting_for_the_user_to_click_confirm",
                                "action_id": action.id,
                                "card": {"title": action.summary["title"], "fields": dict(action.summary["fields"])},
                            }
                        )
                else:
                    result = error("too_many_tool_calls", "No tool calls are left for this question.")
                step.append(
                    AssistantMessage(
                        role="tool",
                        content=clean(result),
                        tool_call_id=kept["id"],
                        # The model may not write its own outcomes.
                        tool_name=kept["name"] if kept["name"] != ACTION_RESULT else "unknown",
                        created_at=datetime.now(UTC),
                    )
                )
                # Reading never keeps anything, and the connection goes back to the pool.
                self.session.rollback()
            added += step
            messages += [to_wire(message) for message in step]
            if round_ == MAX_ROUNDS - 1 or calls_left <= 0:
                messages[-1]["content"] += _LAST_ROUND
        added.append(
            AssistantMessage(
                role="assistant",
                content=clean(reply.content).strip() or NO_ANSWER,
                created_at=datetime.now(UTC),
            )
        )
        return added, actions

    def _complete(self, turn: _Turn, messages: list[dict[str, Any]], specs: list[dict[str, Any]]) -> ChatReply:
        self.session.commit()  # no database connection held while the provider answers
        left = _time_left(turn)
        on_event = turn.on_event
        reply = turn.model.complete(
            messages=messages,
            tools=specs,
            max_tokens=MAX_OUTPUT_TOKENS,
            timeout=min(left, self.settings.assistant_provider_timeout_seconds),
            on_text=(lambda text: on_event("text", {"text": text})) if on_event else None,
        )
        self._record_usage(turn, messages, specs, reply)
        return reply

    def _record_usage(
        self, turn: _Turn, messages: list[dict[str, Any]], specs: list[dict[str, Any]], reply: ChatReply
    ) -> None:
        # Some servers do not count tokens. About 4 characters each keeps the budget working.
        prompt = reply.prompt_tokens or len(f"{messages}{specs}") // 4
        written = len(reply.content) + sum(len(call.arguments) for call in reply.tool_calls)
        completion = reply.completion_tokens or written // 4
        new = insert(AssistantUsage).values(
            organization_id=turn.organization_id,
            day=datetime.now(UTC).date(),
            user_id=turn.user_id,
            requests=1,
            prompt_tokens=prompt,
            completion_tokens=completion,
        )
        self.session.execute(
            new.on_conflict_do_update(
                index_elements=["organization_id", "day", "user_id"],
                set_={
                    name: getattr(AssistantUsage, name) + getattr(new.excluded, name)
                    for name in ("requests", "prompt_tokens", "completion_tokens")
                },
            )
        )
        self.session.commit()
        ASSISTANT_TOKENS.labels(kind="prompt").inc(prompt)
        ASSISTANT_TOKENS.labels(kind="completion").inc(completion)

    # ---- history ----------------------------------------------------------------

    def _history(self, conversation_id: uuid.UUID) -> list[dict[str, Any]]:
        """Earlier questions, answers and what became of proposals, the latest that fit. What other
        tools returned is only kept for the last question, where "which of those…" needs it, and
        only if it fits."""
        is_spoken = or_(
            AssistantMessage.tool_name == ACTION_RESULT,
            and_(AssistantMessage.role != "tool", AssistantMessage.tool_calls.is_(None)),
        )
        in_order = select(AssistantMessage).where(AssistantMessage.conversation_id == conversation_id)
        spoken = list(
            self.session.scalars(
                in_order.where(is_spoken).order_by(AssistantMessage.seq.desc()).limit(HISTORY_MESSAGES)
            )
        )
        if not spoken:
            return []
        last_question = max((row.seq for row in spoken if row.role == "user"), default=0)
        last_turn = list(
            self.session.scalars(in_order.where(AssistantMessage.seq >= last_question).order_by(AssistantMessage.seq))
        )
        if size_of(last_turn) > HISTORY_CHARS:
            last_turn = [
                row for row in last_turn if row.tool_name == ACTION_RESULT or not (row.tool_calls or row.tool_call_id)
            ]
        size = size_of(last_turn)
        earlier: list[AssistantMessage] = []
        for row in spoken:
            if row.seq >= last_question:
                continue
            size += size_of([row])
            if size > HISTORY_CHARS:
                break
            earlier.insert(0, row)
        while earlier and earlier[0].role != "user":
            earlier.pop(0)  # an answer whose question did not fit
        return [to_wire(row) for row in (*earlier, *last_turn)]
