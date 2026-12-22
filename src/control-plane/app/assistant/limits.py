"""How many answers may be in progress in this process."""

from __future__ import annotations

import threading
import uuid
from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager

from app.core.exceptions import AppError


class AnswerSlots:
    """An answer keeps a worker thread waiting for the provider. Too many would leave none for
    the rest of the API, and one organization (with a slow server of its own) must not take them all."""

    def __init__(self, *, total: int, per_organization: int) -> None:
        self._total = total
        self._per_organization = per_organization
        self._used: Counter[uuid.UUID] = Counter()
        self._lock = threading.Lock()

    @contextmanager
    def take(self, organization_id: uuid.UUID) -> Generator[None]:
        with self._lock:
            if self._used.total() >= self._total or self._used[organization_id] >= self._per_organization:
                raise AppError(
                    "assistant_overloaded",
                    "Too many questions are being answered right now. Try again in a moment.",
                    status_code=429,
                    headers={"Retry-After": "5"},
                )
            self._used[organization_id] += 1
        try:
            yield
        finally:
            with self._lock:
                self._used[organization_id] -= 1
                if not self._used[organization_id]:
                    del self._used[organization_id]


ANSWER_SLOTS = AnswerSlots(total=12, per_organization=6)
