"""方法拥有的谱线草稿编辑边界；绑定调用方事务，不打开连接或提交。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ...db import utc_now
from .errors import MethodDomainError
from .line_validation import detect_wavelength
from .lines import MAX_LINE_COUNT, REFERENCE_BASELINE_ID, STANDARD_VALUE_TOLERANCE, canonical_lines, exposure_interval
from .units import UNIT_POWERS, unit_scale
from .values import _json

if TYPE_CHECKING:
    from ...schemas.methods import SpectralLineInput
    from .service import MethodService


@dataclass
class MethodLineDraft:
    method_id: int
    version: int
    state: str
    payload: dict[str, Any]


class MethodLineEditor:
    def __init__(self, connection: sqlite3.Connection, methods: MethodService):
        self._connection = connection
        self._methods = methods

    def load(self, method_id: int) -> MethodLineDraft:
        db = self._connection
        row = db.execute("SELECT * FROM methods WHERE id=? AND status <> 'deleted'", (method_id,)).fetchone()
        if row is None:
            raise MethodDomainError("method_not_found", "方法不存在", status_code=404)
        latest = self._methods.repository._latest_row(db, method_id)
        if latest is None:
            raise MethodDomainError("method_version_not_found", "方法版本不存在", status_code=404)
        from .legacy_values import legacy_payload
        payload = legacy_payload(json.loads(latest["payload_json"]), db, method_id)
        payload["lines"] = canonical_lines(payload.get("lines"), payload.get("conditions", {}))
        return MethodLineDraft(method_id, latest["version"], latest["state"], payload)

    def save(
        self,
        draft: MethodLineDraft,
        actor_user_id: int | None,
        action: str,
        line_id: str | None,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        """创建方法版本、更新时间和谱线审计，按原顺序返回方法视图。"""
        db, methods = self._connection, self._methods
        if action in {"spectral_line.update", "spectral_line.toggle"}:
            invalidate_changed_signals(methods, db, self.load(draft.method_id).payload, draft.payload)
        now = utc_now()
        version, errors = methods._insert_payload_draft(db, draft.method_id, draft.payload, actor_user_id, now)
        db.execute("UPDATE methods SET updated_at=? WHERE id=?", (now, draft.method_id))
        self.audit(draft.method_id, version, actor_user_id, len(errors), action, line_id, details)
        updated = db.execute("SELECT * FROM methods WHERE id=?", (draft.method_id,)).fetchone()
        state = db.execute("SELECT current_method_id FROM method_runtime_state WHERE id=1").fetchone()
        result = methods.repository._method_dict(db, updated, current_id=state[0] if state else None)
        result["changed_line_id"] = line_id
        return result

    def audit(
        self, method_id: int, version: int, actor_user_id: int | None, issue_count: int,
        action: str, line_id: str | None, details: dict[str, Any],
    ) -> None:
        db = self._connection
        actor = self._methods.repository._valid_actor(db, actor_user_id)
        audit = {
            "method_id": method_id,
            "line_id": line_id,
            "version": version,
            "validation_issue_count": issue_count,
            **details,
        }
        db.execute(
            "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
            "details_json, created_at) VALUES (?, ?, 'spectral_line', ?, ?, ?)",
            (actor, action, method_id, _json(audit), utc_now()),
        )


def _signal_definitions(methods: MethodService, db: sqlite3.Connection, payload: dict) -> dict[str, tuple]:
    """只比较影响取谱、寻峰、积分与比值的条件。显示单位及拟合参数不改变实测信号。"""
    conditions = payload.get("conditions") or {}
    common = tuple(conditions.get(key) for key in (
        "calculation_profile", "ccd_layout_id", "pre_excitation_seconds",
        "sampling_period_seconds", "frame_count", "dark_frame_count",
    ))
    turns = conditions.get("angle_exposures")
    turns = turns if isinstance(turns, list) else []

    def assignment(line):
        if not turns or not isinstance(turns[0], dict) or not isinstance(conditions.get("selected_ccds"), list):
            return None
        # 自动分角没有 line_ids，必须按实际波长、有效标定范围及已选 CCD 判定。
        detected = detect_wavelength(methods, db, conditions, line.get("wavelength_nm"),
                                     line.get("actual_wavelength_nm"), line_id=line["id"])
        if not detected["detectable"] or not detected["angle_slot"]:
            return None
        turn = turns[detected["angle_slot"] - 1]
        calibration = turn if len(turns) > 1 else conditions
        # 简单均值实际读取所属转角的平均谱，历史转角不一定保存全部帧。
        interval = exposure_interval(line, conditions) or ("average", turn.get("start_frame"), turn.get("end_frame"))
        return detected["angle_deg"], calibration.get("dispersion_calibration_id"), detected["ccd_index"], interval

    lines = payload.get("lines") or []
    assignments = {line["id"]: assignment(line) for line in lines}
    reference = next((assignments[line["id"]] for line in lines if line["line_type"] == "baseline"), None)
    reference_settings = tuple(conditions.get(key) for key in (
        "reference_wavelength_nm", "actual_reference_wavelength_nm", "reference_width_points",
    ))
    definitions = {}
    for line in lines:
        position = assignments[line["id"]]
        parameters = tuple(line.get(key) for key in (
            "line_type", "element", "wavelength_nm", "actual_wavelength_nm",
            "scan_width_points", "lower_peak", "minimum_peak_ratio", "background_offset_points",
            "peak_mode", "peak_width_points", "internal_standard_mode", "internal_standard_line_id",
            "alignment_line_id", "background_line_id",
        ))
        reference_signal = reference_settings if position and reference and position[0] == reference[0] else None
        definitions[line["id"]] = common, position, parameters, reference_signal
    return definitions


def invalidate_changed_signals(methods: MethodService, db: sqlite3.Connection, source: dict, edited: dict) -> None:
    before, after = _signal_definitions(methods, db, source), _signal_definitions(methods, db, edited)
    changed = {key for key in before if before[key] != after.get(key)}
    # 同一内标或定位线可供多条分析线引用。沿依赖传播，未涉及的标样保持不变。
    while changed:
        dependents = {line["id"] for line in edited["lines"] if any(
            line.get(key) in changed for key in ("internal_standard_line_id", "alignment_line_id", "background_line_id")
        )}
        if dependents <= changed:
            break
        changed.update(dependents)
    for line in edited["lines"]:
        if line["id"] in changed:
            for point in line.get("standard_points") or []:
                point.update(adjusted_intensity=None, intensity_valid=False)


def bind_new_line(conditions: dict, line_id: str, angle: float | None) -> None:
    if angle is None:
        return
    turns = conditions.get('angle_exposures', [])
    targets = [turn for turn in turns if turn.get('angle_deg') == angle]
    if len(turns) < 2 or len(targets) != 1 or not all(isinstance(turn.get('line_ids'), list) for turn in turns):
        raise MethodDomainError('sample_turn_lines_invalid', '请先在方法条件中为各转角分配谱线并保存', fields=['angle_exposures'])
    targets[0]['line_ids'].append(line_id)


def apply_line_input(
    lines: list[dict[str, Any]], line_id: str | None, value: SpectralLineInput,
) -> tuple[str, str, dict[str, Any]]:
    """Apply one editor input in memory. The caller validates the final method and owns the transaction."""
    if line_id is None:
        if value.line_type == "baseline":
            raise MethodDomainError(
                "reference_baseline_exists", "参考基线由方法条件维护，不能重复新增", fields=["line_type"]
            )
        if len(lines) >= MAX_LINE_COUNT:
            raise MethodDomainError("line_limit_exceeded", "每个方法最多保存 300 条谱线", fields=["lines"])
        line = value.model_dump(mode="json")
        line.update(id=uuid.uuid4().hex, order=len(lines), reference_baseline=False)
        if line["actual_wavelength_nm"] is None:
            line["actual_wavelength_nm"] = line["wavelength_nm"]
        lines.append(line)
        return "spectral_line.create", line["id"], {"line_type": line["line_type"], "wavelength_nm": line["wavelength_nm"]}

    index = next((index for index, line in enumerate(lines) if line.get("id") == line_id), None)
    if line_id == REFERENCE_BASELINE_ID or value.line_type == "baseline" or (
        index is not None and lines[index].get("line_type") == "baseline"
    ):
        raise MethodDomainError(
            "reference_baseline_readonly", "参考基线请在方法条件中维护", fields=["line_type"], status_code=409
        )
    if index is None:
        raise MethodDomainError("spectral_line_not_found", "谱线不存在", status_code=404)
    previous = lines[index]
    replacement = value.model_dump(mode="json")
    previous_points = {point["name"]: point for point in previous.get("standard_points", [])}
    kept_names = {point["name"] for point in replacement["standard_points"]}
    removed = [old for name, old in previous_points.items() if name not in kept_names]
    old_unit, new_unit = previous.get("unit", ""), replacement.get("unit", "")
    compatible = old_unit == new_unit or old_unit in UNIT_POWERS and new_unit in UNIT_POWERS
    for point in replacement["standard_points"]:
        old = previous_points.get(point["name"])
        # 改名时编辑器会原样带回旧强度。只追溯已消失的旧点，保留新录入的强度。
        sources = [old] if old else [
            candidate for candidate in removed
            if candidate.get("original_intensity") == point["original_intensity"]
            and candidate.get("adjusted_intensity") == point["adjusted_intensity"]
        ]
        if sources and not any(compatible and abs(
            float(source["value"]) * unit_scale(old_unit) - float(point["value"]) * unit_scale(new_unit)
        ) <= STANDARD_VALUE_TOLERANCE for source in sources):
            point.update(original_intensity=None, adjusted_intensity=None, intensity_valid=False)
    replacement.update(id=line_id, order=previous["order"], reference_baseline=False)
    if replacement["actual_wavelength_nm"] is None:
        replacement["actual_wavelength_nm"] = replacement["wavelength_nm"]
    lines[index] = replacement
    action = "spectral_line.toggle" if previous.get("enabled") != replacement.get("enabled") else "spectral_line.update"
    return action, line_id, {"enabled": replacement["enabled"], "wavelength_nm": replacement["wavelength_nm"]}
