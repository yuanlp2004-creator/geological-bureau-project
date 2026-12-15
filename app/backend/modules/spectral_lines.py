"""Spectral line commands and the public line-rule API for downstream modules."""

from __future__ import annotations

import sqlite3
from copy import deepcopy
from typing import Any

from ..db import Database
from ..schemas.methods import SpectralLineInput
from .methods import MethodDomainError, MethodService
from .methods.line_editing import MethodLineDraft, apply_line_input, bind_new_line
from .methods.line_validation import detect_wavelength, validate_spectral_lines
from .methods.lines import (
    REFERENCE_BASELINE_ID, standard_point_name, method_standard_names,
    method_exposure_mode, exposure_interval, MAX_LINE_COUNT,
    MIN_WAVELENGTH_NM, MAX_WAVELENGTH_NM, DUPLICATE_WAVELENGTH_TOLERANCE_NM,
    MAX_ACTUAL_WAVELENGTH_OFFSET_NM, ELEMENT_MAX_GB18030_BYTES, MIN_STANDARD_POINTS,
    MAX_STANDARD_POINTS, STANDARD_VALUE_TOLERANCE, ELEMENT_SYMBOLS,
    reference_baseline, canonical_lines,
)


class SpectralLineService:
    def __init__(self, database: Database):
        self.database = database
        self.methods = MethodService(database)

    def options(self) -> dict[str, Any]:
        return {
            "element_symbols": list(ELEMENT_SYMBOLS),
            "line_types": [
                {"value": "baseline", "label": "参考基线"},
                {"value": "analysis", "label": "分析线"},
                {"value": "internal_standard", "label": "内标线"},
                {"value": "positioning", "label": "定位线"},
            ],
            "internal_standard_modes": [
                {"value": "none", "label": "无内标"},
                {"value": "background", "label": "背景内标"},
                {"value": "line", "label": "普通内标线"},
            ],
            "peak_modes": [
                {"value": "max_single_point", "label": "最大值"},
                {"value": "gaussian", "label": "高斯曲线"},
            ],
            "fit_modes": [
                {"value": "linear", "label": "直线函数"},
                {"value": "quadratic", "label": "二次曲线"},
                {"value": "cubic", "label": "三次曲线"},
                {"value": "spline", "label": "样条函数"},
            ],
            "coordinate_types": [
                {"value": "normal", "label": "普通坐标"},
                {"value": "logarithmic", "label": "对数坐标"},
            ],
            "limits": {
                "wavelength_nm": [160, 800],
                "duplicate_tolerance_nm": 0.01,
                "actual_offset_nm": 0.3,
                "line_count": 300,
                "scan_width_points": [5, 31],
                "gaussian_points": [3, 9],
                "standard_points": [4, 50],
                "decimal_places": [0, 6],
            },
        }

    def _payload(self, db: sqlite3.Connection, method_id: int) -> tuple[MethodLineDraft, dict[str, Any]]:
        draft = self.methods.bind_line_editor(db).load(method_id)
        return draft, draft.payload

    def _commit(
        self,
        db: sqlite3.Connection,
        row: MethodLineDraft,
        payload: dict[str, Any],
        actor_user_id: int,
        action: str,
        line_id: str | None,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        conditions = payload.get("conditions", {})
        payload["lines"] = canonical_lines(payload.get("lines"), conditions)
        line_errors = validate_spectral_lines(self.methods, db, conditions, payload["lines"])
        if line_errors:
            raise MethodDomainError(
                "invalid_spectral_line",
                "谱线未通过校验",
                fields=sorted({item["field"] for item in line_errors}),
                details={"validation_errors": line_errors},
            )
        row.payload = payload
        return self.methods.bind_line_editor(db).save(row, actor_user_id, action, line_id, details)

    def list(self, method_id: int, *, version: int | None = None) -> dict[str, Any]:
        with self.database.read() as db:
            if version is None:
                draft, payload = self._payload(db, method_id)
            else:
                draft = self.methods.bind_snapshots(db).for_print(method_id, version)
                payload = deepcopy(draft.payload)
                payload['lines'] = canonical_lines(payload.get('lines'), payload.get('conditions', {}))
            conditions = payload.get("conditions", {})
            lines = []
            for line in payload["lines"]:
                item = deepcopy(line)
                item["detectability"] = detect_wavelength(
                    self.methods,
                    db,
                    conditions,
                    item.get("wavelength_nm"),
                    item.get("actual_wavelength_nm"),
                    item.get("scan_width_points"),
                    item.get('id'),
                )
                lines.append(item)
            return {"method_id": method_id, "version": draft.version, "state": draft.state, "lines": lines,
                    "exposure_mode": method_exposure_mode(conditions, lines),
                    "frame_count": conditions.get('frame_count', 20)}

    def detect(
        self, method_id: int, wavelength_nm: float, actual_wavelength_nm: float | None, scan_width_points: int,
        line_id: str | None = None, new_line_angle_deg: float | None = None,
    ) -> dict[str, Any]:
        with self.database.read() as db:
            _, payload = self._payload(db, method_id)
            if line_id is not None and not any(str(line['id']) == line_id for line in payload['lines']):
                raise MethodDomainError('line_not_found', '当前方法中不存在该谱线', fields=['line_id'], status_code=404)
            return detect_wavelength(
                self.methods, db, payload.get("conditions", {}), wavelength_nm, actual_wavelength_nm, scan_width_points,
                line_id, new_line_angle_deg
            )

    def create(self, method_id: int, value: SpectralLineInput, actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            edit = apply_line_input(payload["lines"], None, value)
            bind_new_line(payload['conditions'], edit[1], value.new_line_angle_deg)
            return self._commit(db, row, payload, actor_user_id, *edit)

    def update(self, method_id: int, line_id: str, value: SpectralLineInput, actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            edit = apply_line_input(payload["lines"], line_id, value)
            return self._commit(db, row, payload, actor_user_id, *edit)

    def delete(self, method_id: int, line_id: str, actor_user_id: int) -> dict[str, Any]:
        if line_id == REFERENCE_BASELINE_ID:
            raise MethodDomainError("reference_baseline_readonly", "参考基线不能删除", status_code=409)
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            target = next((line for line in payload["lines"] if line.get("id") == line_id), None)
            if target is None:
                raise MethodDomainError("spectral_line_not_found", "谱线不存在", status_code=404)
            dependent_ids = [
                line.get("id")
                for line in payload["lines"]
                if line.get("background_line_id") == line_id
                or line.get("alignment_line_id") == line_id
                or line.get("internal_standard_line_id") == line_id
            ]
            if dependent_ids:
                raise MethodDomainError(
                    "spectral_line_in_use",
                    "谱线仍被其他谱线引用，不能删除",
                    fields=["line_id"],
                    details={"dependent_line_ids": dependent_ids},
                    status_code=409,
                )
            payload["lines"] = [line for line in payload["lines"] if line.get("id") != line_id]
            for turn in payload['conditions'].get('angle_exposures', []):
                if isinstance(turn.get('line_ids'), list) and line_id in turn['line_ids']:
                    turn['line_ids'].remove(line_id)
            return self._commit(
                db,
                row,
                payload,
                actor_user_id,
                "spectral_line.delete",
                line_id,
                {"wavelength_nm": target.get("wavelength_nm")},
            )

    def reorder(self, method_id: int, line_ids: list[str], actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            movable = [line for line in payload["lines"] if line.get("line_type") != "baseline"]
            expected = [line["id"] for line in movable]
            if len(line_ids) != len(set(line_ids)) or set(line_ids) != set(expected):
                raise MethodDomainError(
                    "line_reorder_mismatch", "排序列表必须包含全部非基线谱线且不能重复", fields=["line_ids"]
                )
            by_id = {line["id"]: line for line in movable}
            baseline = next(line for line in payload["lines"] if line.get("line_type") == "baseline")
            ordered = [by_id[line_id] for line_id in line_ids]
            for order, line in enumerate(ordered, start=1):
                line["order"] = order
            payload["lines"] = [baseline, *ordered]
            return self._commit(db, row, payload, actor_user_id, "spectral_line.reorder", None, {"line_ids": line_ids})
