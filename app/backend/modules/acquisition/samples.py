"""Public projections of acquired samples inside the caller's read or write transaction."""

from __future__ import annotations

import sqlite3

from ..methods import MethodService


class SampleQueries:
    # For quality-control joins, including historical runs. Do not filter by
    # current task status or replace stored repetitions with queue positions.
    REPEATS_SQL = "(SELECT id, task_id, repeat_index, sample_kind FROM acquisition_samples)"

    _FINALIZED = """
        SELECT s.id, s.result_sha256, s.sample_name_original,
               CASE WHEN n.sample_id IS NULL THEN s.sample_name ELSE coalesce(n.number_name, '') END AS sample_name,
               s.task_id, s.repeat_index,
               t.method_version_id, json_extract(t.simulator_json, '$.measure_time') AS measure_time
        FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
        LEFT JOIN acquisition_sample_numbers n ON n.sample_id=s.id
        WHERE s.finalized=1
    """

    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    def latest(self, limit: int) -> list[sqlite3.Row]:
        return self._db.execute(self._FINALIZED + " ORDER BY s.id DESC LIMIT ?", (limit,)).fetchall()

    def finalized(self, sample_id: int) -> sqlite3.Row | None:
        return self._db.execute(self._FINALIZED + " AND s.id=?", (sample_id,)).fetchone()

    # A complete multi-turn sample has its own combined bands. An individual
    # capture_turn of a split task is not an independent sample for calculation.
    _RECALCULABLE = _FINALIZED + f"""
        AND s.status='completed' AND s.sample_kind!='preheat'
        AND t.status='completed' AND t.task_kind='sample' AND t.discarded_at IS NULL
        AND NOT COALESCE(json_extract(t.excitation_condition_json, '$.capture_turn.multiple'), 0)
        AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id)
        AND NOT EXISTS(SELECT 1 FROM acquisition_sample_list l WHERE l.sample_id=s.id AND l.hidden_at IS NOT NULL)
        AND t.method_version_id IN {MethodService.PUBLISHED_VERSION_IDS_SQL}
    """

    def recalculable(self, limit: int, *, before_id: int | None = None,
                     method_version_id: int | None = None) -> list[sqlite3.Row]:
        query = self._RECALCULABLE
        args = []
        if before_id is not None:
            query += " AND s.id<?"
            args.append(before_id)
        if method_version_id is not None:
            query += " AND t.method_version_id=?"
            args.append(method_version_id)
        return self._db.execute(query + " ORDER BY s.id DESC LIMIT ?", (*args, limit)).fetchall()

    def recalculable_sample(self, sample_id: int) -> sqlite3.Row | None:
        return self._db.execute(self._RECALCULABLE + " AND s.id=?", (sample_id,)).fetchone()
