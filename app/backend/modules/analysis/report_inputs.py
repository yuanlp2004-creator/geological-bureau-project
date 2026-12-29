"""报告所需的分析事实快照；读取绑定事务，报告准入与格式规则仍归报告。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ..methods import MethodService
from .repository import AnalysisRepository
from .curve_sources import CurveSources
from .curve_range import annotate_merged_results


def _sample_number_history(snapshot: dict) -> dict[str, list[dict]]:
    """Use only the names frozen in this run, never the current acquisition labels."""
    history: dict[str, list[dict]] = {}
    for item in snapshot.get('samples') or []:
        if not isinstance(item, dict) or 'sample_name_original' not in item:
            continue
        if item['sample_name_original'] == item.get('capture_name') == item.get('name'):
            continue
        group = item.get('sample_group_position')
        key = f'group:{group}' if group is not None else f"task:{item.get('acquisition_task_id')}"
        history.setdefault(key, []).append({
            'id': item['id'], 'sample_name_original': item['sample_name_original'], 'capture_name': item.get('capture_name'),
        })
    return history


@dataclass(frozen=True)
class ReportResultSnapshot:
    quality: dict[str, Any] | None
    merge_id: int | None
    curve_ids: list[int]
    active_curve_ids: list[int]
    curves: list[dict[str, Any] | None]
    _results_json: str
    _curve_fits: dict[int, tuple[dict, str]] = field(default_factory=dict)

    def is_current(self, run_id: int) -> bool:
        return bool(
            self.merge_id and self.quality and self.quality["publishable"] and self.curves
            and set(self.curve_ids) == set(self.active_curve_ids)
            and all(curve and curve["run_id"] == run_id and curve["qc_current"] for curve in self.curves)
        )

    def rows(self) -> list[dict[str, Any]]:
        # Preserve decoding after the caller has checked result validity.
        results = json.loads(self._results_json or "[]")
        annotate_merged_results(results, self._curve_fits)
        return results


class AnalysisReportReader:
    def __init__(self, connection: sqlite3.Connection, methods: MethodService):
        self._connection = connection
        self._methods = methods.bind_snapshots(connection)

    def completed_sources(self) -> list[dict[str, Any]]:
        """List every completed run without loading spectra, results or method snapshots."""
        methods = {}
        sources = []
        for row in self._connection.execute("""
            SELECT r.id, r.name, r.method_id, r.method_version, coalesce(r.completed_at, r.created_at) AS created_at,
                   (SELECT count(*) FROM analysis_run_samples s WHERE s.run_id=r.id) AS record_count
            FROM analysis_runs r WHERE r.status='completed' ORDER BY r.id DESC
        """):
            method_id = row['method_id']
            if method_id not in methods:
                methods[method_id] = self._methods.identity(method_id)
            if method := methods[method_id]:
                sources.append({**dict(row), 'method_name': method.name})
        return sources

    def run(self, run_id: int) -> dict[str, Any] | None:
        row = self._connection.execute("SELECT * FROM analysis_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        method = self._methods.identity(row["method_id"])
        if method is None:
            return None
        return {
            **{key: row[key] for key in (
                "id", "name", "status", "method_version", "method_version_id", "calculation_profile", "result_sha256", "created_at", "completed_at"
            )},
            "method_name": method.name,
            "sample_number_history": _sample_number_history(json.loads(row["input_snapshot_json"])),
        }

    def latest_results(self, run_id: int) -> ReportResultSnapshot:
        db = self._connection
        qc = AnalysisRepository._latest_qc(db, run_id, required=False)
        quality = {key: qc[key] for key in ('id', 'publishable')} if qc is not None else None
        if qc and not quality["publishable"]:
            quality["pending_peak_review"] = any(
                m["included"] and m.get("peak_fallback") and not m.get("peak_confirmed")
                for g in json.loads(qc["groups_json"]) for m in g["members"]
            )
        merge = db.execute(
            "SELECT * FROM analysis_result_merges WHERE run_id=? ORDER BY sequence DESC LIMIT 1", (run_id,)
        ).fetchone()
        if merge is None:
            return ReportResultSnapshot(quality, None, [], [], [], "[]")
        curve_ids = json.loads(merge["curve_snapshot_ids_json"])
        run = db.execute("SELECT method_version_id, calculation_profile FROM analysis_runs WHERE id=?", (run_id,)).fetchone()
        sources = CurveSources(db, run, self.method_payload(run["method_version_id"]))
        active_ids = [
            row[0] for row in db.execute("SELECT curve_snapshot_id FROM analysis_active_curves WHERE run_id=?", (run_id,))
        ]
        curves = []
        fits = {}
        for identifier in curve_ids:
            row = db.execute(
                "SELECT run_id, line_id, qc_snapshot_id, fit_json, coordinate_type, points_json, diagnostics_json "
                "FROM analysis_curve_snapshots WHERE id=?", (identifier,)
            ).fetchone()
            if row is None:
                curves.append(None)
                continue
            current_ids = AnalysisRepository._current_line_qc_ids(db, run_id, row['line_id'], qc) if qc else []
            fits[identifier] = (json.loads(row['fit_json']), row['coordinate_type'])
            curves.append({key: row[key] for key in ('run_id', 'line_id', 'qc_snapshot_id')}
                          | {'qc_current': row['qc_snapshot_id'] in current_ids and sources.accepts(row)})
        return ReportResultSnapshot(quality, int(merge["id"]), curve_ids, active_ids, curves, merge["results_json"], fits)

    def method_payload(self, version_id: int) -> dict[str, Any]:
        snapshot = self._methods.by_id(version_id)
        return snapshot.payload if snapshot is not None else {}
