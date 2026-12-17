"""Public IDs of devices (``k7m2x``): the short name of a device in app addresses.

The platform creates the ID when the device's row is created, so it is unique across all
organizations and a device cannot claim another one's, unlike a MAC address it reports itself.
Every ID ever issued stays in ``device_public_ids``: after a device is deleted, its old addresses
must never open an app on someone else's device.
"""

from __future__ import annotations

import secrets

from sqlalchemy import Connection, Table
from sqlalchemy.dialects.postgresql import insert

# No vowels (no accidental words) and none of 0, 1, l: 28 characters.
PUBLIC_ID_ALPHABET = "23456789bcdfghjkmnpqrstvwxyz"
# About 17 million IDs. New devices get a longer one when these run out; the column holds 16.
PUBLIC_ID_LENGTH = 5
PUBLIC_ID_MAX_LENGTH = 16
_ATTEMPTS_PER_LENGTH = 10


def random_public_id(length: int) -> str:
    return "".join(secrets.choice(PUBLIC_ID_ALPHABET) for _ in range(length))


def issue_public_id(connection: Connection, issued: Table) -> str:
    """Record in ``issued`` and return an ID that no device ever had."""
    for length in range(PUBLIC_ID_LENGTH, PUBLIC_ID_MAX_LENGTH + 1):
        for _ in range(_ATTEMPTS_PER_LENGTH):
            public_id = connection.scalar(
                insert(issued)
                .values(public_id=random_public_id(length))
                .on_conflict_do_nothing()
                .returning(issued.c.public_id)
            )
            if public_id is not None:
                return public_id
    raise RuntimeError("No free device public ID found.")
