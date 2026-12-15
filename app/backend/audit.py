"""Common audit writes participate in the operation's existing transaction."""

from __future__ import annotations

import sqlite3
from typing import Any

from .db import utc_now
from .serialization import stable_json


def existing_actor_id(db: sqlite3.Connection, actor_user_id: int | None) -> int | None:
    """Resolve an optional audit actor. Authorization belongs to the request boundary."""
    if actor_user_id is None:
        return None
    row = db.execute("SELECT 1 FROM users WHERE id=?", (actor_user_id,)).fetchone()
    return actor_user_id if row else None


def record_event(
    db: sqlite3.Connection,
    actor_user_id: int | None,
    action: str,
    target_type: str,
    target_id: int | None,
    details: dict[str, Any],
) -> None:
    db.execute(
        "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (actor_user_id, action, target_type, target_id, stable_json(details), utc_now()),
    )
