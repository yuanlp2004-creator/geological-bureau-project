"""Public projections of acquired samples inside the caller's read or write transaction."""

from __future__ import annotations

import sqlite3


class SampleQueries:
    # For quality-control joins, including historical runs. Do not filter by
    # current task status or replace stored repetitions with queue positions.
    REPEATS_SQL = "(SELECT id, task_id, repeat_index, sample_kind FROM acquisition_samples)"

    _FINALIZED = """
        SELECT s.id, s.result_sha256, s.sample_name, s.task_id, s.repeat_index,
               t.method_version_id, json_extract(t.simulator_json, '$.measure_time') AS measure_time
        FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
        WHERE s.finalized=1
    """

    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    def latest(self, limit: int) -> list[sqlite3.Row]:
        return self._db.execute(self._FINALIZED + " ORDER BY s.id DESC LIMIT ?", (limit,)).fetchall()

    def finalized(self, sample_id: int) -> sqlite3.Row | None:
        return self._db.execute(self._FINALIZED + " AND s.id=?", (sample_id,)).fetchone()
