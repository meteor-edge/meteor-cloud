"""Proposed changes: nothing runs until the person who asked confirms its card."""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.assistant.messages import ACTION_RESULT, append_messages
from app.assistant.models import AssistantAction, AssistantMessage
from app.assistant.schemas import ActionField, ActionView
from app.assistant.settings import USE
from app.assistant.tools import tools_for
from app.assistant.tools.base import Proposal, ToolContext, ToolServices, WriteTool, render
from app.audit.service import OUTCOME_FAILURE, OUTCOME_SUCCESS, AuditRecorder
from app.authorization.service import AuthzService
from app.core.audit_context import current_request_context
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError
from app.identity.models import User

logger = logging.getLogger("app.assistant")

# Long enough to read a card, short enough that what it says is still true.
VALID_FOR = timedelta(minutes=10)


def new_action(
    proposal: Proposal, *, tool: str, organization_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> AssistantAction:
    now = datetime.now(UTC)
    return AssistantAction(
        id=uuid.uuid4(),
        organization_id=organization_id,
        user_id=user_id,
        conversation_id=conversation_id,
        tool=tool,
        arguments=proposal.arguments,
        summary={"title": proposal.title, "fields": proposal.fields, "danger": proposal.danger},
        status="pending",
        expires_at=now + VALID_FOR,
        created_at=now,
    )


def to_view(action: AssistantAction) -> ActionView:
    expired = action.status == "pending" and action.expires_at <= datetime.now(UTC)
    return ActionView(
        id=action.id,
        title=action.summary["title"],
        fields=[ActionField(label=label, value=value) for label, value in action.summary["fields"]],
        danger=action.summary["danger"],
        status="expired" if expired else action.status,
        error=action.error,
        path=(action.result or {}).get("path"),
        note=(action.result or {}).get("note"),
        expires_at=action.expires_at,
    )


class ActionService:
    def __init__(self, session: Session, *, tools: ToolServices) -> None:
        self.session = session
        self.tools = tools
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)

    def _action(self, actor: User, organization_id: uuid.UUID, action_id: uuid.UUID) -> AssistantAction:
        """Only its own user's: anyone else's does not exist."""
        row = self.session.scalar(
            select(AssistantAction).where(
                AssistantAction.id == action_id,
                AssistantAction.organization_id == organization_id,
                AssistantAction.user_id == actor.id,
            )
        )
        if row is None:
            raise NotFoundError("action_not_found", "This proposal does not exist, or was deleted.")
        return row

    def _decide(self, action: AssistantAction, status: str) -> None:
        """Take the card, once: of two clicks at the same time, one gets it."""
        now = datetime.now(UTC)
        taken = self.session.execute(
            update(AssistantAction)
            .where(
                AssistantAction.id == action.id, AssistantAction.status == "pending", AssistantAction.expires_at > now
            )
            .values(status=status, decided_at=now)
            .execution_options(synchronize_session=False)
        )
        if not taken.rowcount:
            self.session.refresh(action)
            if action.status == "pending":
                raise ConflictError("action_expired", "This proposal is too old. Ask again to get a new one.")
            raise ConflictError("action_decided", "This proposal was already confirmed or cancelled.")
        self.session.refresh(action)

    def confirm(self, *, actor: User, organization_id: uuid.UUID, action_id: uuid.UUID) -> ActionView:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, USE)
        action = self._action(actor, organization_id, action_id)
        # The role may have changed since. The service checks again, for this very object.
        tool = tools_for(self.authz.permission_ids_for_role(membership.role_id)).get(action.tool)
        if not isinstance(tool, WriteTool):
            raise ForbiddenError("insufficient_permissions", "Your role no longer allows this change.")
        self._decide(action, "running")
        # Copied: with the chat deleted meanwhile, the row is gone when the change is done.
        view, arguments, conversation_id = to_view(action), action.arguments, action.conversation_id
        # Kept before the change runs: a crash in between leaves "running", never a second run.
        self.session.commit()

        context = ToolContext(actor=actor, organization_id=organization_id, services=self.tools, now=datetime.now(UTC))
        request = current_request_context()
        if request is not None:
            request.metadata = {"via": "assistant", "assistant_action_id": str(action_id)}
        result: dict[str, Any] | None = None
        failure: AppError | None = None
        try:
            done = tool.apply(context, arguments)
            view.path, view.note, view.secret = done.path, done.note, done.secret
            result = {"path": done.path, "note": done.note, "result": json.loads(render(done.result))}
            self.session.commit()
        except AppError as exc:
            failure = exc
        except Exception:
            logger.exception("assistant action %s failed", tool.name)
            failure = AppError("internal_error", "Something went wrong. Check whether the change was made.")
        if failure is not None:
            self.session.rollback()
        self.audit.record(
            action="assistant.action.confirm",
            resource_type="assistant_action",
            actor=actor,
            organization_id=organization_id,
            resource_id=action_id,
            outcome=OUTCOME_FAILURE if failure else OUTCOME_SUCCESS,
            metadata={"tool": tool.name, "title": view.title, **({"error": failure.code} if failure else {})},
        )
        view.status = "failed" if failure else "done"
        view.error = failure.message[:2000] if failure else None
        self.session.execute(
            update(AssistantAction)
            .where(AssistantAction.id == action_id)
            .values(status=view.status, error=view.error, result=result)
        )
        self.session.commit()
        outcome = (
            {"status": "failed", "error": failure.code, "message": view.error}
            if failure
            else {"status": "done", "result": result["result"]}
        )
        self._tell_model(view, conversation_id, outcome)
        return view

    def cancel(self, *, actor: User, organization_id: uuid.UUID, action_id: uuid.UUID) -> ActionView:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, USE)
        action = self._action(actor, organization_id, action_id)
        self._decide(action, "cancelled")
        view = to_view(action)
        self._tell_model(view, action.conversation_id, {"status": "cancelled_by_user"})
        return view

    def _tell_model(self, card: ActionView, conversation_id: uuid.UUID, outcome: dict[str, Any]) -> None:
        """Add the outcome to the conversation, as the call and result shape that providers accept."""
        call_id = f"result_{card.id.hex}"
        now = datetime.now(UTC)
        added = [
            AssistantMessage(
                role="assistant",
                content="",
                tool_calls=[{"id": call_id, "name": ACTION_RESULT, "arguments": "{}"}],
                tool_name=ACTION_RESULT,
                created_at=now,
            ),
            AssistantMessage(
                role="tool",
                content=render({"proposal": card.title, **outcome}),
                tool_call_id=call_id,
                tool_name=ACTION_RESULT,
                created_at=now,
            ),
        ]
        with suppress(NotFoundError):  # the chat was deleted meanwhile
            append_messages(self.session, conversation_id, added)
        self.session.commit()
