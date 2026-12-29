"""标准强度来源检查。只用于新计算和首次签发，保留既有不可变快照。"""
from __future__ import annotations

import json

from ..calculation_profile import calculation_profile


class CurveSources:
    def __init__(self, db, run, payload):
        self.db = db
        # Bound to this read transaction, shared across lines of the same previous run.
        self.previous_quality = {}
        self.version = run["method_version_id"]
        self.profile = run["calculation_profile"]
        conditions = payload.get("conditions", {})
        self.method_compatible = self.profile == calculation_profile(conditions)
        self.profile_declared = bool(conditions.get("calculation_profile") or conditions.get("storage_profile"))
        self.configured_lines = {str(line.get("id")) for line in payload.get("lines") or []
                                 if line.get("standard_points")}

    def accepts(self, row, *, adjustment=False) -> bool:
        """异档历史只能沿用可追溯的本档实测或本档曲线，不能只看运行标签。"""
        if self.method_compatible:
            return True
        while True:
            points = json.loads(row["points_json"])
            if not points:
                # 仅保留早期无档案、无建法标准点的独立拟合。异档有建法点但缺来源时不能沿用。
                return not self.profile_declared and row["line_id"] not in self.configured_lines
            unresolved = [p for p in points
                          if (p.get("original_intensity") is not None or p.get("adjusted_intensity") is not None)
                          and p.get("intensity_profile") != self.profile
                          and not (p.get("qc_group") and p.get("source") != "stored_standard")]
            if not unresolved:
                return True
            # 早期快照中，stored_standard 同时表示建法强度和前批次实测强度。
            # 仅当记录了上游 ID 才能确认后者，下一批必须来自更早的同版本同档案。
            if adjustment:
                bound = self.db.execute(
                    "SELECT diagnostics_json FROM analysis_curve_snapshots WHERE adjustment_set_id=? ORDER BY id LIMIT 1",
                    (row["id"],),
                ).fetchone()
                if not bound:
                    return False
                diagnostics = bound["diagnostics_json"]
                adjustment = False
            else:
                diagnostics = row["diagnostics_json"]
            source = json.loads(diagnostics).get("source_snapshot_id")
            if not source or any(p.get("source") != "stored_standard" for p in unresolved):
                return False
            row = self.db.execute(
                "SELECT cs.run_id, cs.line_id, cs.points_json, cs.diagnostics_json "
                "FROM analysis_curve_snapshots cs JOIN analysis_runs r ON r.id=cs.run_id "
                "WHERE cs.id=? AND cs.run_id<? AND cs.line_id=? AND cs.publishable=1 "
                "AND r.method_version_id=? AND r.calculation_profile=?",
                (source, row["run_id"], row["line_id"], self.version, self.profile),
            ).fetchone()
            if not row:
                return False

    def tag_points(self, points, source_id=None):
        # 新工作区已过滤建法强度。把档案随点保存，后续手调或本批校正不丢失来源。
        if not self.method_compatible:
            for point in points:
                point["intensity_profile"] = self.profile
                if source_id and point.get("source") == "stored_standard":
                    point["source_snapshot_id"] = source_id
        return points
