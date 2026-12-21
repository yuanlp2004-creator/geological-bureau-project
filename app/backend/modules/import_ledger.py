"""Transaction-bound evidence shared by MTD import and historical method reads.

Only this adapter accesses legacy_import_entities. Every lookup uses the caller's
snapshot, including the fallback for versions created before evidence was embedded.
"""

import json
import sqlite3
from typing import Any

from ..serialization import json_sha256, stable_json


class ImportLedger:
    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    def method_evidence(self, method_id: int, source_sha256: str) -> dict[str, Any]:
        row = self._db.execute(
            "SELECT details_json FROM legacy_import_entities "
            "WHERE entity_type='method' AND target_id=? AND source_sha256=? ORDER BY id DESC LIMIT 1",
            (method_id, source_sha256),
        ).fetchone()
        return json.loads(row["details_json"]).get("evidence", {}) if row else {}

    def method_ids(self, legacy_id: int) -> tuple[int, ...]:
        rows = self._db.execute(
            "SELECT DISTINCT target_id FROM legacy_import_entities WHERE entity_type='method' AND "
            "legacy_key=? AND target_id IS NOT NULL ORDER BY target_id",
            (str(int(legacy_id)),),
        )
        return tuple(int(row["target_id"]) for row in rows)

    def method_id(self, legacy_id: int) -> int | None:
        ids = self.method_ids(legacy_id)
        return ids[0] if len(ids) == 1 else None

    def contains(self, source_sha256: str) -> bool:
        return self._db.execute(
            "SELECT 1 FROM legacy_import_entities WHERE source_sha256=? LIMIT 1", (source_sha256,)
        ).fetchone() is not None

    def record(
        self,
        *,
        run_id: str,
        source_sha256: str,
        entity_type: str,
        legacy_key: str,
        target_id: int | None,
        payload: Any,
        details: Any,
        now: str,
    ) -> None:
        self._db.execute(
            "INSERT INTO legacy_import_entities(run_id, source_sha256, entity_type, "
            "legacy_key, target_id, payload_sha256, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, source_sha256, entity_type, legacy_key, target_id, json_sha256(payload), stable_json(details), now),
        )
