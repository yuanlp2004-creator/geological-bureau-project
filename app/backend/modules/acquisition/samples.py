"""Public projections of acquired samples inside the caller's read or write transaction."""

from __future__ import annotations

import sqlite3

from ..methods import MethodService


class SampleQueries:
    # For quality-control joins, including historical runs. Do not filter by
    # current task status or replace stored repetitions with queue positions.
    REPEATS_SQL = "(SELECT id, task_id, repeat_index, sample_kind FROM acquisition_samples)"

    # Session IDs are assigned by the server and survive queue advances and retests.
    # Older independent tasks must never merge just because their names match.
    FILE_GROUP_SQL = """coalesce(
        'session:' || nullif(json_extract(t.excitation_condition_json, '$.sample_session_id'), '')
            || ':' || t.method_version_id || ':' || s.storage_mode,
        'task:' || t.id)"""

    _FIELDS = """
        SELECT s.id, s.result_sha256, s.sample_name_original,
               CASE WHEN n.sample_id IS NULL THEN s.sample_name ELSE coalesce(n.number_name, '') END AS sample_name,
               s.task_id, s.repeat_index,
               t.method_version_id, json_extract(t.simulator_json, '$.measure_time') AS measure_time
    """
    _SOURCE = """
        FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
        LEFT JOIN acquisition_sample_numbers n ON n.sample_id=s.id
        WHERE s.finalized=1
    """
    _FINALIZED = _FIELDS + _SOURCE

    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    def latest(self, limit: int) -> list[sqlite3.Row]:
        return self._db.execute(self._FINALIZED + " ORDER BY s.id DESC LIMIT ?", (limit,)).fetchall()

    def finalized(self, sample_id: int) -> sqlite3.Row | None:
        return self._db.execute(self._FINALIZED + " AND s.id=?", (sample_id,)).fetchone()

    # A complete multi-turn sample has its own combined bands. An individual
    # capture_turn of a split task is not an independent sample for calculation.
    _COMPLETE_REPEAT = f"""
        AND s.status='completed' AND s.sample_kind!='preheat'
        AND t.task_kind='sample'
        AND NOT COALESCE(json_extract(t.excitation_condition_json, '$.capture_turn.multiple'), 0)
        AND t.method_version_id IN {MethodService.PUBLISHED_VERSION_IDS_SQL}
    """
    _REMOVED = """(t.discarded_at IS NOT NULL
        OR EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id)
        OR EXISTS(SELECT 1 FROM acquisition_sample_list l WHERE l.sample_id=s.id AND l.hidden_at IS NOT NULL))"""
    _RECALCULABLE = _FINALIZED + _COMPLETE_REPEAT + " AND t.status='completed' AND NOT " + _REMOVED
    _WORK_FILE = _FIELDS + f""", t.name AS task_name, s.storage_mode,
        {FILE_GROUP_SQL} AS file_group, {_REMOVED} AS removed
    """ + _SOURCE + _COMPLETE_REPEAT

    def work_file_sample(self, sample_id: int, *, include_removed: bool = False) -> sqlite3.Row | None:
        """A committed repeat can be saved while its task is waiting for the next one."""
        query = self._WORK_FILE + " AND s.id=?"
        if not include_removed:
            query += " AND NOT " + self._REMOVED
        return self._db.execute(query, (sample_id,)).fetchone()

    def work_file_members(self, sample_id: int) -> list[sqlite3.Row]:
        """Return this batch's valid records in acquisition order, independent of later renumbering."""
        sample = self.work_file_sample(sample_id)
        if sample is None:
            return []
        query = self._WORK_FILE + f" AND {self.FILE_GROUP_SQL}=? AND NOT {self._REMOVED} ORDER BY s.id"
        return self._db.execute(query, (sample['file_group'],)).fetchall()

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
