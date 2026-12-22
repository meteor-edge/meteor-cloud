"""An answer as server-sent events, while it is made."""

from __future__ import annotations

import json
import logging
import math
from collections.abc import AsyncIterator, Callable
from typing import Any

import anyio
from anyio.streams.memory import MemoryObjectReceiveStream
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

from app.assistant.chat import OnEvent
from app.core.exceptions import AppError
from app.core.metrics import UNHANDLED_EXCEPTIONS

logger = logging.getLogger("app.assistant")

# Proxies close a connection that is silent for long, often after 60 seconds.
PING_SECONDS = 15.0


class AnswerStream(StreamingResponse):
    """Runs ``answer`` in a worker thread and sends what it reports, then its result as ``done``.

    What fails before the first event is an ordinary error response. The answer is finished and
    stored also when the client goes away, and the request (with its database session) lasts until then.
    """

    def __init__(self, answer: Callable[[OnEvent], BaseModel]) -> None:
        super().__init__(
            iter(()),
            media_type="text/event-stream",
            # nginx holds responses back unless told not to.
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self._answer = answer

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        failure: Exception | None = None
        sender, events = anyio.create_memory_object_stream[Any](math.inf)

        def work() -> None:
            def report(item: Any) -> None:
                anyio.from_thread.run_sync(sender.send_nowait, item)

            try:
                result = self._answer(lambda name, data: report((name, data)))
                report(("done", result.model_dump(mode="json")))
            except Exception as exc:
                report(exc)

        async def run() -> None:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(work)

        with sender, events:
            async with anyio.create_task_group() as group:
                group.start_soon(run)
                first = await events.receive()
                # Raised below: a task group would wrap it.
                if isinstance(first, Exception):
                    failure = first
                else:
                    self.body_iterator = _body(first, events)
                    try:
                        await super().__call__(scope, receive, send)
                    except Exception as exc:
                        failure = exc
        if failure is not None:
            raise failure


async def _body(first: Any, events: MemoryObjectReceiveStream[Any]) -> AsyncIterator[str]:
    item = first
    while True:
        if isinstance(item, Exception):
            yield _event("error", _error(item))
            return
        if item is None:
            yield ": waiting\n\n"
        else:
            yield _event(*item)
            if item[0] == "done":
                return
        item = None
        with anyio.move_on_after(PING_SECONDS):
            item = await events.receive()


def _event(name: str, data: dict[str, Any]) -> str:
    # json.dumps leaves no line break in the data, which would end it.
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


def _error(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, AppError):
        return {"code": exc.code, "message": exc.message, "status": exc.status_code}
    # The response has started as a 200, so nothing else counts it.
    UNHANDLED_EXCEPTIONS.inc()
    logger.error("answering failed", exc_info=exc)
    return {"code": "internal_error", "message": "Something went wrong. Try again.", "status": 500}
