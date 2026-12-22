"""Assistant settings per organization, and each member's private conversations."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, TimestampMixin, UUIDPrimaryKeyMixin


class AssistantSettings(Base, TimestampMixin):
    """The organization's AI provider. No row: the assistant is off."""

    __tablename__ = "assistant_settings"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    # NULL: the default provider and model (app.assistant.settings).
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # AES-GCM sealed (app.core.secretbox), context "assistant-key:<organization id>"; never returned by the API.
    api_key_sealed: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    api_key_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    # NULL: ASSISTANT_DAILY_TOKEN_BUDGET.
    daily_token_budget: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Whether the last request with these settings worked. NULL: none yet.
    connected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class AssistantConversation(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One chat. Only its own user can read it."""

    __tablename__ = "assistant_conversations"
    __table_args__ = (
        Index("ix_assistant_conversations_owner", "organization_id", "user_id", "updated_at"),
        Index("ix_assistant_conversations_updated_at", "updated_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    # Set while an answer is being written, so one conversation has one answer at a time.
    # A time, not a flag: a crashed worker must not lock the conversation for good.
    busy_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AssistantMessage(Base, UUIDPrimaryKeyMixin):
    """What was said, in the shape the model gets it back: user, assistant or tool."""

    __tablename__ = "assistant_messages"
    __table_args__ = (UniqueConstraint("conversation_id", "seq", name="uq_assistant_messages_conversation_seq"),)

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    tool_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AssistantAction(Base, UUIDPrimaryKeyMixin):
    """A change the assistant proposed. It runs only when its user confirms it."""

    __tablename__ = "assistant_actions"
    __table_args__ = (Index("ix_assistant_actions_conversation_id", "conversation_id"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False
    )
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    # Checked when proposed, and again when confirmed.
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # What the card shows: title, fields, whether it is dangerous.
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # pending | running | done | failed | cancelled (expired: pending past expires_at)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", server_default="pending")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AssistantUsage(Base):
    """Tokens per member and UTC day. The organization's budget is the sum of its rows."""

    __tablename__ = "assistant_usage"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    requests: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    prompt_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    completion_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
