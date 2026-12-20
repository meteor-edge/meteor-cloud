"""Message ids the SDK generates are UUIDv7, like the data plane's own."""

from __future__ import annotations

import re
import time
import uuid

from meteorcloud.aio import _message_id

UUID7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def test_message_ids_are_uuidv7_and_carry_the_time():
    before = time.time_ns() // 1_000_000
    ids = [_message_id() for _ in range(200)]
    after = time.time_ns() // 1_000_000
    assert len(set(ids)) == 200
    for value in ids:
        assert UUID7.match(value), value
        parsed = uuid.UUID(value)
        assert parsed.version == 7
        assert before <= parsed.int >> 80 <= after
