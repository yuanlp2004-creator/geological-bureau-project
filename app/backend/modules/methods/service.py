"""方法版本业务事务和对外兼容服务入口。"""

from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from typing import Any
from .line_validation import validate_spectral_lines
from .lines import canonical_lines
from ...db import Database, utc_now
from ...schemas.methods import MethodCondition, MethodCreate, MethodLineEdit, MethodSave, MethodUpdate
from .values import _condition_patch, _json, _normalize_conditions, validate_method_name, DEFAULT_CONDITIONS
from .errors import MethodDomainError
from .geometry import MethodGeometry, MethodLineLocator, prepared_layout_geometry
from .repository import ArchivedCalibrations, MethodRepository
from .runtime import MethodRuntime
from .validation import MethodValidator
from .snapshots import MethodSnapshotReader
from .line_editing import MethodLineEditor, apply_line_input, bind_new_line, invalidate_changed_signals
from .units import convert_line_unit


class MethodService:
    # 与各业务模块的不可变方法版本引用组合查询，不依赖当前打开的方法。
    PUBLISHED_VERSION_IDS_SQL = "(SELECT id FROM method_versions WHERE state='published')"

    def __init__(self, database: Database, *, archived_calibrations: ArchivedCalibrations | None = None):
        self.database = database
        self.geometry = MethodGeometry()
        self.repository = MethodRepository(database, self.geometry, archived_calibrations)
        self.validation = MethodValidator(database, self.repository, self.geometry)
        self.runtime = MethodRuntime(database, self.repository)

    @staticmethod
    def bind_snapshots(connection: sqlite3.Connection) -> MethodSnapshotReader:
        """Bind read operations to the caller's existing transaction; never commit."""
        return MethodSnapshotReader(connection)

    def bind_line_editor(self, connection: sqlite3.Connection) -> MethodLineEditor:
        return MethodLineEditor(connection, self)

    def reference_offset(self, conditions: dict[str, Any]) -> dict[str, Any]:
        with self.database.read() as db:
            geometry = self.bind_geometry(db, conditions)
            theory = float(conditions['reference_wavelength_nm'])
            actual = float(conditions['actual_reference_wavelength_nm'])
            left, right = geometry.locate(theory), geometry.locate(actual)
            if left is None:
                raise MethodDomainError('reference_offset_outside_ccd', '基线波长超出 CCD 范围')
            position = {'ccd_index': left.ccd_index, 'reference_point_index': round(left.point)}
            if right is None or left.ccd_index != right.ccd_index:
                message = '实际波长超出 CCD 范围' if right is None else '两个波长不在同一 CCD'
                raise MethodDomainError('reference_offset_outside_ccd', message, details=position)
            return {**position, 'wavelength_delta_nm': actual - theory,
                    'point_delta': round(right.point) - position['reference_point_index']}

    def save_calibrated_positions(self, preview: dict, actor_user_id: int) -> dict:
        with self.database.write() as db:
            source = self.bind_snapshots(db).by_id(preview['method_version_id'], published_only=True)
            if source is None:
                raise MethodDomainError('method_version_not_found', '校正来源方法不存在')
            editor = self.bind_line_editor(db)
            draft = editor.load(source.method.id)
            previous = draft.payload.get('daily_calibration', {})
            if (draft.state == 'draft' and previous.get('source_key') == preview['source_key']
                    and previous.get('saved_version') == draft.version):
                return self.repository._method_dict(db, db.execute('SELECT * FROM methods WHERE id=?', (source.method.id,)).fetchone())
            if draft.version != source.version and not (draft.state == 'draft' and previous.get('source_version_id') == source.version_id and previous.get('saved_version') == draft.version):
                raise MethodDomainError('method_calibration_version_changed', '方法已有更新，请使用最新发布版本重新校正；现有草稿已保留', status_code=409)
            # 连续校线及还原始终与同一已发布版本比较，不让中途的草稿永久抹去建法强度。
            original = {line["id"]: line for line in source.payload.get("lines") or []}
            positions = {row['line_id']: row for row in preview['positions']}
            for line in draft.payload['lines']:
                if draft.version != source.version and "standard_points" in original.get(line["id"], {}):
                    line["standard_points"] = deepcopy(original[line["id"]]["standard_points"])
                row = positions.get(line['id'])
                if row is None:
                    continue
                wave = row['measured_wavelength_nm']
                if not row['found'] or abs(wave - line['wavelength_nm']) > 0.3:
                    raise MethodDomainError('method_calibration_offset_invalid', '实测波长偏移超限或没有有效峰')
                line['actual_wavelength_nm'] = wave
                if line['line_type'] == 'baseline':
                    draft.payload['conditions']['actual_reference_wavelength_nm'] = wave
            invalidate_changed_signals(self, db, source.payload, draft.payload)
            draft.payload['daily_calibration'] = {'source_key': preview['source_key'], 'run_id': preview['run_id'],
                                                 'sample_position': preview['sample_position'], 'source_version_id': source.version_id,
                                                 'mode': preview.get('mode', 'measured'), 'scope': preview.get('scope', 'all'),
                                                 'saved_version': self.repository._next_version(db, source.method.id)}
            canonical, errors = self._validate_payload(draft.payload, db)
            if errors:
                raise MethodDomainError('method_calibration_validation_failed', '校正后的方法未通过校验', details={'validation_errors': errors})
            draft.payload = canonical
            return editor.save(draft, actor_user_id, 'method.daily_calibration.save', None, draft.payload['daily_calibration'])

    def upgrade_legacy_semantics(self, method_id: int, expected_hash: str, source: dict, source_hash: str, actor: int) -> dict:
        with self.database.write() as db:
            latest = self.bind_snapshots(db).for_print(method_id)
            if latest.content_sha256 != expected_hash:
                raise MethodDomainError('legacy_method_changed', '方法已更新，请刷新后重试', status_code=409)
            editor = self.bind_line_editor(db)
            draft = editor.load(method_id)
            if draft.payload.get('legacy_migration', {}).get('semantics_revision') == 'spec-gap-20261008':
                return self.repository._method_dict(db, db.execute('SELECT * FROM methods WHERE id=?', (method_id,)).fetchone())
            conditions = draft.payload['conditions']
            for key in ('legacy_exposure_mode', 'legacy_exposure_interval'):
                conditions.setdefault(key, source['conditions'][key])
            original_lines = {line['id']: line for line in source['lines']}
            for line in draft.payload['lines']:
                raw = original_lines.get(line['id'])
                if raw and line['element'] == raw['element'] and abs(line['wavelength_nm'] - raw['wavelength_nm']) < 1e-7:
                    for key in ('exposure_start_frame', 'exposure_end_frame'):
                        line.setdefault(key, raw[key])
            draft.payload['legacy_migration'].update(evidence=source['evidence'], modified_at=source['modified_at'], semantics_revision='spec-gap-20261008')
            from .legacy_values import legacy_payload
            draft.payload = legacy_payload(draft.payload)
            canonical, errors = self._validate_payload(draft.payload, db)
            if errors:
                raise MethodDomainError('legacy_method_upgrade_invalid', '补全后的方法未通过校验，原版本已保留', details={'validation_errors': errors})
            draft.payload = canonical
            return editor.save(draft, actor, 'method.legacy_semantics.upgrade', None, {'source_sha256': source_hash})

    def prepare_legacy_exposure_repair(self, method_id: int, source_hash: str, actor: int) -> str | None:
        from .legacy_values import restore_imported_exposure

        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            method = db.execute("SELECT name FROM methods WHERE id=? AND status<>'deleted'", (method_id,)).fetchone()
            if method is None:
                return None
            editor = self.bind_line_editor(db)
            draft = editor.load(method_id)
            if draft.payload.get('legacy_migration', {}).get('source_sha256') != source_hash or not restore_imported_exposure(draft.payload):
                return None
            payload, errors = self._validate_payload(draft.payload, db)
            if errors:
                return None
            draft.payload = payload
            editor.save(draft, actor, 'method.legacy_semantics.upgrade', None, {'source_sha256': source_hash, 'repair': 'exposure_mode'})
            return method['name']

    @classmethod
    def sample_plan(cls, connection: sqlite3.Connection, version_id: int) -> dict[str, Any]:
        from .sample_plan import sample_plan
        snapshot = MethodSnapshotReader(connection).by_id(version_id, published_only=True)
        if snapshot is None:
            raise MethodDomainError('method_revision_not_found', '未找到已发布方法修订')
        return sample_plan(cls, connection, snapshot)

    def current_working_angles(self) -> list[float]:
        from .sample_plan import configured_angles
        version = self.current()["referenced_version"]
        if not version or not version["conditions"].get("angle_exposures"):
            return []
        return [row["angle_deg"] for row in configured_angles(version["conditions"])]

    def preliminary_turns(self, connection: sqlite3.Connection, version_id: int) -> dict[str, Any]:
        """Color calibration can be collected before angle-to-line calibration exists."""
        from .sample_plan import configured_angles

        snapshot = self.bind_snapshots(connection).by_id(version_id, published_only=True)
        if snapshot is None:
            raise MethodDomainError('method_revision_not_found', '未找到已发布方法修订')
        conditions = snapshot.payload['conditions']
        geometry = self.bind_geometry(connection, conditions)
        selected = conditions['selected_ccds']
        angles = list(configured_angles(conditions))
        for angle in angles:
            indices = angle.get('ccd_indices')
            if indices is not None and (not isinstance(indices, list) or not indices
                    or any(type(index) is not int for index in indices) or len(indices) != len(set(indices))
                    or not set(indices) <= set(selected)):
                raise MethodDomainError('sample_turn_ccds_invalid', '转角关联的CCD不属于方法已选CCD',
                                        details={'angle_deg': angle['angle_deg']})
            reference = angle.get('dispersion_calibration_id')
            if reference is not None:
                locator = self.bind_geometry(connection, {**conditions, 'dispersion_calibration_id': reference})
                angle['reference_coefficients'] = locator.prepared_layout()['ws_cof']
        return {'layout_id': geometry.layout_id, 'layout': geometry.prepared_layout(),
                'selected_ccds': selected, 'angles': angles, 'method_content_sha256': snapshot.content_sha256}

    @staticmethod
    def bind_geometry(connection: sqlite3.Connection, conditions: dict[str, Any]) -> MethodLineLocator:
        """使用调用方事务读取方法几何快照，不另开连接或提交。"""
        layout = MethodRepository._layout(connection, conditions.get("ccd_layout_id", "default"))
        dispersion = MethodRepository._dispersion(connection, conditions.get("dispersion_calibration_id", "default"))
        if layout is None or dispersion is None:
            raise MethodDomainError("method_geometry_missing", "方法引用的 CCD 布局或色散校准不存在")
        if dispersion['ccd_layout_id'] != layout['id']:
            raise MethodDomainError('method_geometry_mismatch', '色散标定与CCD布局不匹配')
        return MethodLineLocator(layout, dispersion, MethodGeometry())

    def layout_geometry(self, connection: sqlite3.Connection, layout_id: int) -> dict:
        """读取采集引用的谱板几何，不要求它关联某条色散曲线。"""
        layout = self.repository._layout(connection, layout_id)
        if layout is None:
            raise MethodDomainError('method_geometry_missing', '采集引用的 CCD 布局不存在')
        return prepared_layout_geometry(layout)

    def _canonical_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        from .legacy_values import legacy_payload
        result = legacy_payload(payload)
        conditions = result.get("conditions", deepcopy(DEFAULT_CONDITIONS))
        result["conditions"] = conditions
        result["lines"] = canonical_lines(result.get("lines"), conditions)
        result["payload_schema"] = "method-v2-lines"
        return result

    def _validate_payload(
        self, payload: dict[str, Any], db: sqlite3.Connection
    ) -> tuple[dict[str, Any], list[dict[str, str]]]:
        canonical = self._canonical_payload(payload)
        errors = self.validation.validate_conditions(canonical["conditions"], db)
        errors.extend(validate_spectral_lines(self, db, canonical["conditions"], canonical["lines"]))
        return canonical, errors

    def _check_archived_calibrations(self, db: sqlite3.Connection, method_id: int, conditions: dict) -> None:
        lookup = self.repository.archived_calibrations
        archived = lookup(db) if lookup else set()
        if not archived:
            return

        def references(values):
            primary = values.get("dispersion_calibration_id", "default")
            entries = [(None, "dispersion_calibration_id", primary)]
            turns = values.get("angle_exposures")
            if (isinstance(turns, list) and len(turns) == 1 and isinstance(turns[0], dict)
                    and type(turns[0].get("angle_deg")) in (int, float)):
                # 单转角直接使用全局标定。改动唯一转角也会在新角度使用该标定。
                entries.append((turns[0]["angle_deg"], "dispersion_calibration_id", primary))
            elif isinstance(turns, list) and len(turns) > 1:
                entries.extend((turn.get("angle_deg"), f"angle_exposures.{index}.dispersion_calibration_id",
                                turn.get("dispersion_calibration_id")) for index, turn in enumerate(turns)
                               if isinstance(turn, dict) and type(turn.get("angle_deg")) in (int, float))
            for angle, field, reference in entries:
                if type(reference) in (str, int):
                    row = self.repository._dispersion(db, reference)
                    if row and row["id"] in archived:
                        yield (angle, row["id"]), field

        previous = self.repository._published_row(db, method_id)
        prior = dict(references(json.loads(previous["payload_json"])["conditions"])) if previous else {}
        for key, field in references(conditions):
            if key not in prior:
                message = "色散曲线已归档，请先恢复或选择其他曲线"
                raise MethodDomainError("calibration_archived", message, fields=[field],
                    details={"validation_errors": [{"field": field, "code": "calibration_archived", "message": message}]})

    def _insert_payload_draft(
        self,
        db: sqlite3.Connection,
        method_id: int,
        payload: dict[str, Any],
        actor_user_id: int | None,
        now: str,
    ) -> tuple[int, list[dict[str, str]]]:
        version = self.repository._next_version(db, method_id)
        canonical, errors = self._validate_payload(payload, db)
        self._check_archived_calibrations(db, method_id, canonical["conditions"])
        db.execute(
            "INSERT INTO method_versions(method_id, version, state, payload_json, validation_errors_json, created_at, created_by) "
            "VALUES (?, ?, 'draft', ?, ?, ?, ?)",
            (
                method_id,
                version,
                _json(canonical),
                _json(errors),
                now,
                self.repository._valid_actor(db, actor_user_id),
            ),
        )
        return version, errors

    def create(self, payload: MethodCreate, actor_user_id: int) -> dict[str, Any]:
        name = validate_method_name(payload.name)
        conditions = _normalize_conditions({}, payload.conditions)
        if conditions.get('exposure_mode') is None:
            conditions['exposure_mode'] = 'line_interval' if conditions.get('legacy_exposure_mode') else 'simple_mean'
        work_type = payload.work_type.strip()
        if not work_type:
            raise MethodDomainError("work_type_required", "工作类型不能为空", fields=["work_type"])
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.repository._duplicate_name(db, name):
                raise MethodDomainError("method_name_exists", "方法名称已存在", status_code=409)
            now = utc_now()
            cursor = db.execute(
                "INSERT INTO methods(name, description, work_type, status, current_version, created_at, updated_at) "
                "VALUES (?, ?, ?, 'active', NULL, ?, ?)",
                (name, payload.description.strip(), work_type, now, now),
            )
            method_id = int(cursor.lastrowid)
            version, errors = self._insert_payload_draft(db, method_id, {"conditions": conditions}, actor_user_id, now)
            self.repository._audit(
                db,
                self.repository._valid_actor(db, actor_user_id),
                "method.create",
                method_id,
                {"name": name, "version": version, "validation_issue_count": len(errors)},
            )
            row = db.execute("SELECT * FROM methods WHERE id=?", (method_id,)).fetchone()
            return self.repository._method_dict(db, row)

    def update(self, method_id: int, payload: MethodUpdate, actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._update_in_transaction(db, method_id, payload, actor_user_id)

    @staticmethod
    def _check_version(latest: sqlite3.Row | None, expected: int | None) -> None:
        if expected is not None and (latest is None or latest["version"] != expected):
            raise MethodDomainError(
                "method_version_changed", "方法已有更新，本次未保存；请先保留输入并刷新核对", status_code=409
            )

    def _apply_edits(
        self, db: sqlite3.Connection, source: dict[str, Any], conditions: MethodCondition | dict[str, Any] | None,
        line_edit: MethodLineEdit | None, *, explicit_draft: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], tuple[str, str, dict[str, Any]] | None]:
        result = deepcopy(source)
        # 先以编辑器显示的单位应用谱线，再随整套方法换算一次。两处编辑共用最终校验。
        edit = apply_line_input(result["lines"], line_edit.line_id, line_edit.input) if line_edit else None
        current = source["conditions"]
        patch = _condition_patch(conditions)
        unit_changes = []
        # 回传未改动的旧版条件时，保留原存储档案、曝光语义和版本。
        if explicit_draft or any(key not in current or current[key] != value for key, value in patch.items()):
            updated = _normalize_conditions(current, patch)
            result["conditions"] = updated
            if updated.get("analysis_unit") != current.get("analysis_unit"):
                for index, line in enumerate(result["lines"]):
                    converted = convert_line_unit(line, updated.get("analysis_unit", ""))
                    if converted.get("unit") != line.get("unit"):
                        unit_changes.append({"line_id": line.get("id"), "from": line.get("unit"), "to": converted["unit"]})
                    result["lines"][index] = converted
        if line_edit and line_edit.line_id is None and edit:
            bind_new_line(result['conditions'], edit[1], line_edit.input.new_line_angle_deg)
        invalidate_changed_signals(self, db, source, result)
        return result, unit_changes, edit

    def _update_in_transaction(
        self, db: sqlite3.Connection, method_id: int, payload: MethodUpdate, actor_user_id: int
    ) -> dict[str, Any]:
        row = db.execute("SELECT * FROM methods WHERE id=?", (method_id,)).fetchone()
        if row is None or row["status"] == "deleted":
            raise MethodDomainError("method_not_found", "方法不存在", status_code=404)
        now = utc_now()
        actor_id = self.repository._valid_actor(db, actor_user_id)
        if payload.name is not None:
            name = validate_method_name(payload.name)
            if self.repository._duplicate_name(db, name, method_id):
                raise MethodDomainError("method_name_exists", "方法名称已存在", status_code=409)
            if name != row["name"]:
                db.execute("UPDATE methods SET name=?, updated_at=? WHERE id=?", (name, now, method_id))
                self.repository._audit(db, actor_id, "method.rename", method_id, {"from": row["name"], "to": name})
        metadata: dict[str, Any] = {}
        if payload.description is not None and payload.description.strip() != row["description"]:
            metadata["description"] = payload.description.strip()
        if payload.work_type is not None:
            work_type = payload.work_type.strip()
            if not work_type:
                raise MethodDomainError("work_type_required", "工作类型不能为空", fields=["work_type"])
            if work_type != row["work_type"]:
                metadata["work_type"] = work_type
        if metadata:
            db.execute(
                "UPDATE methods SET description=COALESCE(?, description), work_type=COALESCE(?, work_type), updated_at=? WHERE id=?",
                (metadata.get("description"), metadata.get("work_type"), now, method_id),
            )
            self.repository._audit(db, actor_id, "method.metadata.update", method_id, metadata)
        saving = isinstance(payload, MethodSave)
        line_edit = payload.line_edit if saving else None
        edit = None
        if payload.conditions is not None or line_edit:
            editor = self.bind_line_editor(db)
            source = editor.load(method_id).payload
            updated, unit_changes, edit = self._apply_edits(
                db, source, payload.conditions, line_edit, explicit_draft=not saving
            )
            if not saving or updated != source:
                version, errors = self._insert_payload_draft(db, method_id, updated, actor_user_id, now)
                db.execute("UPDATE methods SET updated_at=? WHERE id=?", (now, method_id))
                self.repository._audit(
                    db, actor_id, "method.update", method_id,
                    {"version": version, "validation_issue_count": len(errors), "unit_changes": unit_changes},
                )
                if edit:
                    editor.audit(method_id, version, actor_id, len(errors), *edit)
        row = db.execute("SELECT * FROM methods WHERE id=?", (method_id,)).fetchone()
        current = db.execute("SELECT current_method_id FROM method_runtime_state WHERE id=1").fetchone()
        result = self.repository._method_dict(db, row, current_id=current[0] if current else None)
        if edit:
            result["changed_line_id"] = edit[1]
        return result

    def publish(self, method_id: int, actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            return self._publish_in_transaction(db, method_id, actor_user_id)

    def _publish_in_transaction(
        self, db: sqlite3.Connection, method_id: int, actor_user_id: int
    ) -> dict[str, Any]:
        row = db.execute("SELECT * FROM methods WHERE id=?", (method_id,)).fetchone()
        if row is None or row["status"] == "deleted":
            raise MethodDomainError("method_not_found", "方法不存在", status_code=404)
        latest = self.repository._latest_row(db, method_id)
        if latest is None or latest["state"] != "draft":
            raise MethodDomainError("method_draft_missing", "没有待发布的方法草稿", status_code=409)
        payload = json.loads(latest["payload_json"])
        payload, errors = self._validate_payload(payload, db)
        self._check_archived_calibrations(db, method_id, payload["conditions"])
        if errors:
            raise MethodDomainError(
                "invalid_method_draft",
                "方法草稿未通过发布校验",
                fields=sorted({error["field"] for error in errors}),
                details={"validation_errors": errors},
            )
        version = self.repository._next_version(db, method_id)
        now = utc_now()
        actor_id = self.repository._valid_actor(db, actor_user_id)
        db.execute(
            "INSERT INTO method_versions(method_id, version, state, payload_json, validation_errors_json, created_at, created_by) "
            "VALUES (?, ?, 'published', ?, '[]', ?, ?)",
            (method_id, version, _json(payload), now, actor_id),
        )
        db.execute(
            "UPDATE methods SET current_version=?, updated_at=? WHERE id=?",
            (version, now, method_id),
        )
        db.execute(
            "UPDATE method_runtime_state SET current_version=?, action_state='idle', updated_at=? "
            "WHERE id=1 AND current_method_id=?",
            (version, now, method_id),
        )
        self.repository._audit(db, actor_id, "method.publish", method_id, {"version": version})
        row = db.execute("SELECT * FROM methods WHERE id=?", (method_id,)).fetchone()
        current = db.execute("SELECT current_method_id FROM method_runtime_state WHERE id=1").fetchone()
        return self.repository._method_dict(db, row, current_id=current[0] if current else None)

    def save(self, method_id: int, payload: MethodSave, actor_user_id: int) -> dict[str, Any]:
        """Validate and publish the edited method in one rollback boundary."""
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM methods WHERE id=?", (method_id,)).fetchone()
            if row is None or row["status"] == "deleted":
                raise MethodDomainError("method_not_found", "方法不存在", status_code=404)
            latest = self.repository._latest_row(db, method_id)
            self._check_version(latest, payload.expected_latest_version)
            try:
                updated = self._update_in_transaction(db, method_id, payload, actor_user_id)
                latest = self.repository._latest_row(db, method_id)
                if latest is not None and latest["state"] == "published":
                    return updated
                published = self._publish_in_transaction(db, method_id, actor_user_id)
                if "changed_line_id" in updated:
                    published["changed_line_id"] = updated["changed_line_id"]
                return published
            except MethodDomainError as exc:
                if exc.code != "invalid_method_draft":
                    raise
                errors = exc.details.get("validation_errors", [])
                message = errors[0]["message"] if errors else "方法条件或谱线未通过校验"
                raise MethodDomainError(
                    "invalid_method_save", f"方法未保存：{message}", fields=exc.fields, details=exc.details
                ) from exc

    def copy(
        self, method_id: int, name: str, actor_user_id: int, *, expected_latest_version: int | None = None,
        conditions: MethodCondition | dict[str, Any] | None = None, line_edit: MethodLineEdit | None = None,
    ) -> dict[str, Any]:
        name = validate_method_name(name)
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute("SELECT * FROM methods WHERE id=? AND status <> 'deleted'", (method_id,)).fetchone()
            if source is None:
                raise MethodDomainError("method_not_found", "方法不存在", status_code=404)
            if self.repository._duplicate_name(db, name):
                raise MethodDomainError("method_name_exists", "方法名称已存在", status_code=409)
            self._check_version(self.repository._latest_row(db, method_id), expected_latest_version)
            editor = self.bind_line_editor(db)
            source_payload = editor.load(method_id).payload
            edited, unit_changes, edit = self._apply_edits(db, source_payload, conditions, line_edit)
            now = utc_now()
            cursor = db.execute(
                "INSERT INTO methods(name, description, work_type, status, current_version, created_at, updated_at) "
                "VALUES (?, ?, ?, 'active', NULL, ?, ?)",
                (name, source["description"], source["work_type"], now, now),
            )
            new_id = int(cursor.lastrowid)
            version, errors = self._insert_payload_draft(db, new_id, edited, actor_user_id, now)
            if errors and edited != source_payload:
                raise MethodDomainError(
                    "invalid_method_copy", f"方法未另存：{errors[0]['message']}",
                    fields=sorted({error["field"] for error in errors}), details={"validation_errors": errors},
                )
            if edit:
                editor.audit(new_id, version, actor_user_id, len(errors), *edit)
            self.repository._audit(
                db,
                self.repository._valid_actor(db, actor_user_id),
                "method.copy",
                new_id,
                {
                    "source_method_id": method_id,
                    "unit_changes": unit_changes,
                    "version": version,
                    "validation_issue_count": len(errors),
                },
            )
            row = db.execute("SELECT * FROM methods WHERE id=?", (new_id,)).fetchone()
            result = self.repository._method_dict(db, row)
            if edit:
                result["changed_line_id"] = edit[1]
            return result

    _layout_geometry = staticmethod(MethodGeometry._layout_geometry)

    _wave_to_step = staticmethod(MethodGeometry._wave_to_step)

    _step_to_wave = staticmethod(MethodGeometry._step_to_wave)

    def _reference_position(
        self, wave: float, layout: sqlite3.Row, dispersion: sqlite3.Row
    ) -> tuple[int, float, bool] | None:
        return self.geometry._reference_position(wave, layout, dispersion)

    _valid_actor = staticmethod(MethodRepository._valid_actor)

    _next_version = staticmethod(MethodRepository._next_version)

    _latest_row = staticmethod(MethodRepository._latest_row)

    _published_row = staticmethod(MethodRepository._published_row)

    _layout = staticmethod(MethodRepository._layout)

    _dispersion = staticmethod(MethodRepository._dispersion)

    _version_dict = staticmethod(MethodRepository._version_dict)

    def _method_dict(
        self, db: sqlite3.Connection, row: sqlite3.Row, *, current_id: int | None = None
    ) -> dict[str, Any]:
        return self.repository._method_dict(db, row, current_id=current_id)

    _duplicate_name = staticmethod(MethodRepository._duplicate_name)

    def list(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        return self.repository.list(include_deleted=include_deleted)

    def get(self, method_id: int, *, include_deleted: bool = False) -> dict[str, Any]:
        return self.repository.get(method_id, include_deleted=include_deleted)

    def versions(self, method_id: int) -> list[dict[str, Any]]:
        return self.repository.versions(method_id)

    def _calibration_option(self, layout: sqlite3.Row, calibration: sqlite3.Row) -> dict[str, Any]:
        return self.repository._calibration_option(layout, calibration)

    def options(self) -> dict[str, Any]:
        return self.repository.options()

    _audit = staticmethod(MethodRepository._audit)

    _issue = staticmethod(MethodValidator._issue)

    def validate_conditions(
        self, conditions: dict[str, Any], db: sqlite3.Connection | None = None
    ) -> list[dict[str, str]]:
        return self.validation.validate_conditions(conditions, db)

    def open(self, method_id: int, actor_user_id: int, *, resume_paused: bool = False) -> dict[str, Any]:
        return self.runtime.open(method_id, actor_user_id, resume_paused=resume_paused)

    def pause(self, method_id: int, actor_user_id: int, *, paused: bool = True) -> dict[str, Any]:
        return self.runtime.pause(method_id, actor_user_id, paused=paused)

    def delete(self, method_id: int, actor_user_id: int) -> dict[str, Any]:
        return self.runtime.delete(method_id, actor_user_id)

    def current(self) -> dict[str, Any]:
        return self.runtime.current()
