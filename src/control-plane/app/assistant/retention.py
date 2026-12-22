"""Deletes old conversations. Tables: assistant_conversations and what hangs off it."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.assistant.models import AssistantConversation
from app.core.config import get_settings

logger = logging.getLogger("app.assistant")

INTERVAL_SECONDS = 3600


def delete_old_conversations(session: Session, *, days: int) -> int:
    result = session.execute(
        delete(AssistantConversation)
        .where(AssistantConversation.updated_at < datetime.now(UTC) - timedelta(days=days))
        .execution_options(synchronize_session=False)
    )
    session.commit()
    return result.rowcount


def _run_once() -> int:
    from app.core.database import SessionLocal

    with SessionLocal() as session:
        return delete_old_conversations(session, days=get_settings().assistant_retention_days)


async def run_assistant_retention() -> None:
    """Every hour, in a worker thread. Several workers doing it at once is harmless."""
    while True:
        await asyncio.sleep(INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(_run_once)
        except Exception:
            logger.exception("Deleting old assistant conversations failed")
