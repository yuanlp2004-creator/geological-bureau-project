from __future__ import annotations
from .candidate import calculate_candidate, peak_fallback_reason, validate_internal_standard
import json
import sqlite3
from typing import Any
from ..calculation_profile import calculation_profile
from ..methods import MethodService, MethodDomainError
from ..spectral_lines import exposure_interval, method_standard_names
from .errors import AnalysisError
from .rules import _operational_lines, internal_standard_diagnostic


def _analysis_sample_kind(row: dict[str, Any], name: str, standards: set[str]) -> str:
    kind = row["sample_kind"]
    if row.get('number_position') is not None:
        return 'standard' if name.strip().casefold() in standards else 'normal'
    if row["management_sample"] or kind not in {"normal", "test", "standard"}:
        return kind
    # 早期队列只识别 S0–S15。普通样按锁定方法补认，自定义类型仅在改号时重判。
    if kind == "normal" or row["post_named"] or name != row["sample_name"]:
        if name.strip().casefold() in standards:
            return "standard"
        if kind == "standard":
            return "normal"
    return kind


def _capture_groups(ordered, standards):
    # Keep the user's measurement order. The editable table, however, expands
    # repeats consecutively, so record its source IDs in the corresponding order.
    groups = {}
    numbered = []
    for row in ordered:
        name = row['sample_name']
        if not name:
            key = ('empty', row['id'])
        elif row['number_position'] is not None:
            key = (row['number_group'], row['number_position'], name)
        else:
            key = ('task', row['task_id'], name)
        position, _, ids = groups.setdefault(key, (len(groups), name, []))
        # A confirmed blank consumes a source slot, never a measurement row.
        if name:
            numbered.append((row, name, position, len(ids), _analysis_sample_kind(row, name, standards)))
        ids.append(row['id'])
    entries = []
    source_ids = []
    for _, name, ids in groups.values():
        entries.append({'name': name, 'repeats': len(ids) if name else 0})
        source_ids.extend(ids)
    return numbered, {'source_sample_ids': source_ids, 'entries': entries}


class AnalysisInputs:
    def __init__(self, methods: MethodService):
        self.methods = methods

    @staticmethod
    def resolve_capture_kinds(samples, snapshots):
        assigned = [row for row in samples if row['number_position'] is not None]
        versions = {row['method_version_id'] for row in assigned}
        standards = {item.version_id: method_standard_names(_operational_lines(item.payload))
                     for item in snapshots if item.version_id in versions}
        for row in assigned:
            row['sample_kind'] = _analysis_sample_kind(row, row['sample_name'], standards.get(row['method_version_id'], set()))

    @staticmethod
    def sample_geometry(db, sample_id, geometry):
        """A migrated spectrum keeps its own dispersion, even within the allowed drift."""
        from ..acquisition import AcquisitionService

        source = AcquisitionService.sample_source_metadata(db, sample_id)
        if source.get('source_format') in {'cdt', 'cmt'} and source.get('source_layout'):
            return geometry.with_legacy_layout(source['source_layout'])
        return geometry

    @staticmethod
    def line_location(db, sample_id, line):
        from ..acquisition import AcquisitionService, AcquisitionError

        try:
            return AcquisitionService.line_location(db, sample_id, line.get('source_line_id', line['id']))
        except AcquisitionError as exc:
            raise AnalysisError(exc.code, exc.message, details={'sample_id': sample_id, 'line_id': line['id']}) from exc

    @staticmethod
    def check_legacy_layout(geometry, layout, lines, drift):
        check = geometry.check_legacy_layout(layout, allow_drift_um=drift, lines=lines)
        if check.reason:
            raise AnalysisError('analysis_legacy_geometry_mismatch', '旧样品与方法的 CCD 布局或色散曲线差异过大',
                                details={'reason': check.reason, 'offset_um': check.coefficient_offset_um,
                                         'allow_ccd_drift_um': drift})

    @staticmethod
    def check_legacy_line_drift(geometry, lines, drift: int) -> None:
        for line in lines:
            wave = float(line['wavelength_nm'])
            actual = float(line.get('actual_wavelength_nm') or wave)
            offset = int(line.get('background_offset_points') or 0)
            for check_wave, shift, field in [(wave, 0, '理论位置'), (actual, 0, '实际位置'),
                    *([(actual, offset, '背景位置')] if offset and line['line_type'] != 'positioning' else [])]:
                if not geometry.within_legacy_drift(check_wave, drift, offset_points=shift):
                    raise AnalysisError('analysis_legacy_line_drift_outside_ccd',
                        f"{line['element']} {wave:.4f} 的{field}超出 CCD 安全边界",
                        details={'line_id': line['id'], 'position': field, 'allow_ccd_drift_um': drift})

    def candidate(
        self,
        db: sqlite3.Connection,
        run: sqlite3.Row,
        payload: dict[str, Any],
        lines: list[dict[str, Any]],
        sample_position: int,
        line_position: int,
        forced_position: int | None = None,
    ) -> dict[str, Any]:
        sample = db.execute(
            "SELECT * FROM analysis_run_samples WHERE run_id=? AND position=?", (run["id"], sample_position)
        ).fetchone()
        if sample is None:
            raise AnalysisError("analysis_checkpoint_invalid", "分析样品检查点不存在")
        line = lines[line_position]
        conditions = payload.get("conditions", {})
        snapshot = run['input_snapshot_json']
        saved_positions = (json.loads(snapshot)['samples'][sample_position].get('saved_line_positions', {})
                           if '"saved_line_positions"' in snapshot else {})
        try:
            geometry = self.methods.bind_geometry(db, conditions)
        except MethodDomainError as exc:
            if exc.code != "method_geometry_missing":
                raise
            raise AnalysisError(
                "analysis_geometry_missing", "方法引用的 CCD 布局或色散校准不存在", details={"line_id": line.get("id")}
            ) from exc
        from ..acquisition import AcquisitionService, AcquisitionError
        location = self.line_location(db, sample['acquisition_sample_id'], line)
        if not location:
            geometry = self.sample_geometry(db, sample['acquisition_sample_id'], geometry)
        elif location['dispersion_calibration_id'] != conditions.get('dispersion_calibration_id'):
            geometry = self.methods.bind_geometry(db, {
                **conditions, 'dispersion_calibration_id': location['dispersion_calibration_id']})
        detected = geometry.locate(float(line.get("actual_wavelength_nm") or line["wavelength_nm"])) if not location else None
        if detected is None and location is None:
            raise AnalysisError(
                "analysis_line_outside_ccd",
                "谱线不在当前 CCD 覆盖范围内",
                details={"line_id": line.get("id"), "wavelength_nm": line.get("wavelength_nm")},
            )
        ccd_index, expected_float = (location['ccd_index'], location['point_index']) if location else detected[:2]
        method_position = expected_float
        saved_point = self._saved_point(saved_positions, line.get('source_line_id', line['id']), ccd_index, location)
        calibration = json.loads(run['measurement_calibration_json'] or '{}')
        alignment = calibration.get('positions', {})
        anchor = self._aligned_point(alignment, line['id'], ccd_index, location, None)
        # The current F5/F6 preview supersedes the capture center only on the
        # calibrated sample. Both are centers for a fresh quantitative search.
        checked = sample_position == calibration.get('sample_position') and anchor is not None
        search_center = anchor if checked else saved_point
        if anchor is not None:
            expected_float = anchor
        elif run['calculation_profile'] == 'legacy_2_0_2' and line.get('line_type') != 'baseline':
            expected_float += self.reference_shift(db, sample['acquisition_sample_id'], lines, geometry, location)
        if calibration and run['calculation_profile'] == 'legacy_2_0_2' and saved_point is None:
            first = calibration['sample_position']
            # Each leg starts from the saved calibration, then follows the previous sample.
            if sample_position not in (first, first - 1):
                predecessor = sample_position - 1 if sample_position > first else sample_position + 1
                previous = db.execute(
                    "SELECT peak_position FROM analysis_line_results WHERE run_id=? AND sample_position=? AND line_id=?",
                    (run['id'], predecessor, str(line['id'])),
                ).fetchone()
                if previous is not None:
                    expected_float = previous['peak_position']
        band = next((band for band in AcquisitionService.band_metadata(db, sample['acquisition_sample_id'])
                     if band['ccd_index'] == ccd_index and (not location or (
                         band.get('turn_index') == location['turn_index'] and band.get('angle_deg') == location['angle_deg']))), None)
        if band is None:
            raise AnalysisError(
                "analysis_band_missing",
                "谱线对应的 CCD 谱带不存在",
                details={
                    "sample_id": sample["acquisition_sample_id"],
                    "line_id": line.get("id"),
                    "ccd_index": ccd_index,
                },
            )
        interval = exposure_interval(line, conditions)
        try:
            values = AcquisitionService.interval_band(db, sample['acquisition_sample_id'], ccd_index, interval,
                turn_index=location['turn_index'] if location else None)['points']
        except AcquisitionError as exc:
            raise AnalysisError(exc.code, exc.message, details=exc.details) from exc
        turn_offsets: dict[int | None, dict[str, int]] = {}
        prior_results: dict[str, dict[str, Any]] = {}
        for row in db.execute(
            (
                "SELECT lr.line_id, lr.sample_position, lr.peak_position, lr.peak_height, lr.background, lr.expected_position, "
                "lr.intermediates_json, lr.net_signal, lr.quantitative_signal, i.id AS intervention_id, i.action AS intervention_action "
                "FROM analysis_line_results lr LEFT JOIN analysis_interventions i "
                "ON i.id=lr.intervention_id AND i.action='accept' WHERE lr.run_id=? AND lr.sample_position=?"
            ),
            (run["id"], sample_position),
        ).fetchall():
            prior_results[str(row["line_id"])] = dict(row)
            intermediates = json.loads(row["intermediates_json"] or "{}")
            corrected_expected = int(
                intermediates.get("corrected_expected_position", round(float(row["expected_position"])))
            )
            offsets = turn_offsets.setdefault(intermediates.get('turn_index'), {})
            offsets[str(row["line_id"])] = int(row["peak_position"] - corrected_expected)
        if interval is not None and line.get('internal_standard_mode') == 'line' and not line.get('legacy_mapped_internal'):
            internal = next((item for item in lines if item['id'] == line.get('internal_standard_line_id')
                             and item['line_type'] == 'internal_standard'), None)
            prior = prior_results.get(str(line.get('internal_standard_line_id')))
            prior_interval = json.loads(prior['intermediates_json']).get('measurement_interval') if prior else None
            if internal is not None and tuple(prior_interval or ()) != tuple(interval):
                internal_location = self.line_location(db, sample['acquisition_sample_id'], internal)
                detected_internal = geometry.locate(float(internal.get('actual_wavelength_nm') or internal['wavelength_nm']))
                if internal_location is None and detected_internal is None:
                    raise AnalysisError('analysis_internal_standard_missing', '内标线超出 CCD')
                internal_ccd = internal_location['ccd_index'] if internal_location else detected_internal.ccd_index
                internal_point = internal_location['point_index'] if internal_location else detected_internal.point
                internal_anchor = self._aligned_point(alignment, internal['id'], internal_ccd, internal_location, None)
                if internal_anchor is not None:
                    internal_point = internal_anchor
                # 不同曝光区间使用自己的谱带，从当前内标中心重新寻峰。
                internal_center = None
                if internal_anchor is None or sample_position != calibration.get('sample_position'):
                    internal_center = self._saved_point(saved_positions, internal.get('source_line_id', internal['id']),
                                                        internal_ccd, internal_location)
                internal_turn = internal_location['turn_index'] if internal_location else None
                try:
                    internal_values = AcquisitionService.interval_band(db, sample['acquisition_sample_id'], internal_ccd, interval,
                        turn_index=internal_location['turn_index'] if internal_location else None)['points']
                except AcquisitionError as exc:
                    raise AnalysisError(exc.code, exc.message, details=exc.details) from exc
                prior_results[str(internal['id'])] = calculate_candidate(internal, lines, sample_position, line_position,
                    internal_ccd, internal_point, internal_values, turn_offsets.get(internal_turn, {}), prior_results,
                    run['calculation_profile'], None, search_center=internal_center)
        offsets = turn_offsets.get(location['turn_index'] if location else None, {})
        internal_id = str(line.get("internal_standard_line_id"))
        needs_internal = line["line_type"] == "analysis" and line.get("internal_standard_mode") == "line"
        missing = needs_internal and (internal_id not in prior_results or not any(
            item["line_type"] == "internal_standard" and str(item["id"]) == internal_id for item in lines
        ))
        # Keep only the detector observation for a broken historic reference. Mark it invalid
        # before writing the candidate so neither QC nor recalculation can use the raw signal.
        measured_line = {**line, "internal_standard_mode": "none"} if missing else line
        candidate = calculate_candidate(measured_line, lines, sample_position, line_position, ccd_index, expected_float, values,
            offsets, prior_results, run["calculation_profile"], forced_position, search_center=search_center)
        if line['line_type'] in {'baseline', 'positioning'}:
            # Inspect the selected exposure against the method, independent of F5/F6,
            # previously saved points and any manual choice in this checkpoint.
            observation = AcquisitionService.spectral_quality(
                db, sample['acquisition_sample_id'], values=values, ccd_index=ccd_index, line_type=line['line_type'],
                expected_position=method_position, scan_width_points=line.get('scan_width_points'),
                interval=interval, turn_index=location['turn_index'] if location else None,
            )
            if observation:
                candidate['spectral_quality'] = observation
        candidate['intermediates']['position_source'] = (
            'manual_review' if forced_position is not None else 'calibration' if checked
            else 'saved_capture' if saved_point is not None else 'automatic')
        if saved_point is not None and not checked:
            candidate['intermediates']['saved_capture_position'] = saved_point
        if line["line_type"] == "analysis":
            internal = (candidate if line.get("internal_standard_mode") == "background"
                        else None if missing else prior_results.get(internal_id))
            try:
                weak_internal = validate_internal_standard(line, internal, run["calculation_profile"],
                                                           allow_peak_fallback=True)
                reason = peak_fallback_reason(line, lines, candidate, weak_internal)
                if reason:
                    candidate["intermediates"]["peak_fallback"] = reason
                if weak_internal:
                    candidate["intermediates"]["invalid_internal_standard"] = internal_standard_diagnostic(
                        line, lines, "内标峰值未达标")
            except AnalysisError as exc:
                # Keep the measured values for review. QC must not use a compatibility
                # floor or a failed peak search as a valid denominator.
                candidate["intermediates"]["invalid_internal_standard"] = internal_standard_diagnostic(line, lines, exc.message)
        candidate['intermediates']['exposure_interval'] = interval
        if band['storage_mode'] == 'full_interval':
            candidate['intermediates']['measurement_interval'] = interval or (1, band['burn_frame_count'])
        if location:
            candidate['intermediates'].update(turn_index=location['turn_index'], angle_deg=location['angle_deg'])
        if interval and needs_internal and not missing:
            internal_result = prior_results[str(line['internal_standard_line_id'])]
            if 'intermediates_json' in internal_result:
                internal_result = dict(internal_result)
                internal_result['intermediates'] = json.loads(internal_result.pop('intermediates_json'))
                internal_result['interval_source'] = 'confirmed_result'
            else:
                internal_result['interval_source'] = 'different_exposure'
            candidate['intermediates']['interval_internal_standard'] = internal_result
        return candidate

    def reference_shift(self, db, sample_id, lines, geometry, location):
        reference = next((item for item in lines if item.get('line_type') == 'baseline'), None)
        if not reference:
            return 0
        target = self.line_location(db, sample_id, reference)
        if (target or {}).get('turn_index') != (location or {}).get('turn_index'):
            return 0
        theory = geometry.locate(reference['wavelength_nm'])
        stored = geometry.locate(reference.get('actual_wavelength_nm') or reference['wavelength_nm'])
        if not theory or not stored or theory.ccd_index != stored.ccd_index:
            return 0
        return round(stored.point) - round(theory.point)

    @staticmethod
    def _saved_point(positions, line_id, ccd_index, location):
        saved = positions.get(str(line_id))
        turn = location['turn_index'] if location else 0
        if saved and saved['ccd_index'] == ccd_index and saved['turn_index'] == turn:
            return saved['point_index']
        return None

    @staticmethod
    def _aligned_point(positions: dict, line_id, ccd_index: int, location: dict | None, fallback: float | None) -> float | None:
        anchor = positions.get(str(line_id))
        turn = location['turn_index'] if location else None
        return anchor['measured_point'] if anchor and anchor['ccd_index'] == ccd_index and anchor.get('turn_index') == turn else fallback

    def prepare_run(self, db: sqlite3.Connection, payload: dict[str, Any], sample_ids: list[int], *, previous=None):
        from ..acquisition import AcquisitionError, AcquisitionService

        by_id = AcquisitionService.analysis_sample_inputs(db, sample_ids)
        if len(by_id) != len(sample_ids):
            raise AnalysisError("analysis_sample_not_found", "一个或多个采集样品不存在", status_code=404)
        blockers = {row["analysis_blocker"] for row in by_id.values()} - {None}
        if "discarded" in blockers:
            raise AnalysisError("analysis_sample_discarded", "已删除的异常样品不能用于新分析", status_code=409)
        # 数据库 IN 查询不保证顺序，必须按用户选择恢复样品顺序，再锁定同一已发布方法版本。
        ordered = [by_id[value] for value in sample_ids]
        confirmed = payload.get('confirmed_capture_numbers')
        if confirmed is not None and confirmed != [
                {key: row[key] for key in ('sample_name', 'number_group', 'number_position')} for row in ordered]:
            raise AnalysisError('analysis_capture_number_changed', '摄谱样号或重复分组已变化，请重新选择谱图并核对样号',
                                status_code=409)
        if "preheat" in blockers:
            raise AnalysisError("analysis_sample_preheat", "预热记录仅供观察，请选择正式摄谱样品", status_code=409)
        if "incomplete_turn" in blockers:
            raise AnalysisError("analysis_sample_turn_incomplete", "单角记录仅供观察，请选择包含全部转角的样品摄谱记录")
        if "conversion_required" in blockers:
            raise AnalysisError("analysis_sample_conversion_required", "请先选择蒸发记录的帧区间并转为样品，再进行分析")
        names = payload.get('sample_names')
        numbering = payload.get("sample_numbering")
        if numbering is not None and names is not None:
            raise AnalysisError("analysis_sample_numbering_conflict", "样号表与逐条编号不能同时提交", status_code=422)
        if names is not None:
            if len(names) != len(ordered) or any(not isinstance(name, str) or len(name.strip()) > 20 for name in names):
                raise AnalysisError('analysis_sample_names_invalid', '样品编号必须逐条对应记录，且不能超过20个字符', status_code=422)
            names = [name.strip() for name in names]
            grouped_names = {}
            for row, name in zip(ordered, names):
                if row['task_id'] in grouped_names and grouped_names[row['task_id']] != name:
                    raise AnalysisError('analysis_repeat_names_mismatch', '同一样品的重复记录必须使用相同编号', status_code=422)
                grouped_names[row['task_id']] = name
        if "not_finalized" in blockers:
            raise AnalysisError("analysis_sample_not_finalized", "只能分析已完成且已固化的采集样品")
        if blockers:
            raise AnalysisError("analysis_method_mismatch", "所选样品未引用有效方法版本")
        method_version_ids = {row["method_version_id"] for row in ordered}
        selected_version_id = payload.get("method_version_id")
        if selected_version_id is None:
            if len(method_version_ids) != 1:
                raise AnalysisError("analysis_method_mismatch", "所选样品未引用同一方法版本")
            selected_version_id = next(iter(method_version_ids))
        if any(int(row["method_version_id"] or 0) != int(selected_version_id) for row in ordered):
            raise AnalysisError("analysis_method_mismatch", "所选样品与分析方法版本不一致")
        version = self.methods.bind_snapshots(db).by_id(selected_version_id, published_only=True)
        if version is None:
            raise AnalysisError("analysis_method_version_not_found", "已发布方法版本不存在", status_code=404)
        method_payload = version.payload
        conditions = method_payload.get("conditions", {})
        profile = payload.get("calculation_profile") or calculation_profile(conditions)
        if profile not in {"legacy_2_0_2", "modern_v1"}:
            raise AnalysisError("analysis_profile_invalid", "计算档案无效", status_code=422)
        legacy_line_map = None
        if profile == "legacy_2_0_2" and conditions.get("storage_profile") == "legacy_specdirect_202":
            uses_intervals = conditions.get("legacy_exposure_mode") is True and conditions.get("exposure_mode") != "simple_mean"
            legacy_line_map = "exposure_intervals" if uses_intervals else "wavelength"
        lines = _operational_lines(method_payload, legacy_line_map=legacy_line_map)
        if not any(line.get("line_type") == "analysis" for line in lines):
            raise AnalysisError("analysis_lines_missing", "方法版本没有已启用的分析线")
        standards = method_standard_names(lines)
        numbered_samples = []
        capture_numbering = None
        if previous is not None:
            prior = {s['id']: s for s in previous['samples']}
            names = [prior[row['id']]['name'] for row in ordered]
            if previous.get('sample_numbering'):
                # Group by the prior analysis identity, even when repeats are no longer adjacent.
                numbered = [dict(row, sample_name=prior[row['id']]['name'], number_group='analysis',
                                 number_position=prior[row['id']]['sample_group_position']) for row in ordered]
                numbered_samples, capture_numbering = _capture_groups(numbered, standards)
                numbered_samples = [(by_id[row['id']], *group) for row, *group in numbered_samples]
                other = [i for i in previous['sample_numbering']['source_sample_ids'] if i not in prior]
                capture_numbering['source_sample_ids'].extend(other)
                capture_numbering['entries'].extend({'name': '', 'repeats': 0} for _ in other)
        elif numbering is None and names is None and any(row['number_position'] is not None for row in ordered):
            numbered_samples, capture_numbering = _capture_groups(ordered, standards)
        if numbering is not None:
            used_standards = set()
            entries = []
            offset = 0
            for group_position, entry in enumerate(numbering):
                name, repeats = entry["name"].strip(), entry["repeats"]
                if len(name) > 20 or not isinstance(repeats, int) or not 0 <= repeats <= 10 or bool(name) != bool(repeats):
                    raise AnalysisError("analysis_sample_numbering_invalid", "空样占一条谱带，有效样号须填写重复次数", status_code=422)
                end = offset + max(repeats, 1)
                if end > len(ordered):
                    raise AnalysisError("analysis_sample_numbering_capacity", "样号占用谱带超过当前批次的谱带限制", status_code=422)
                folded_name = name.casefold()
                kind = "standard" if folded_name in standards else "normal"
                if kind == "standard":
                    if folded_name in used_standards:
                        raise AnalysisError("analysis_standard_number_duplicate", f"同名标准样号 {name} 已存在", status_code=422)
                    used_standards.add(folded_name)
                for repeat, row in enumerate(ordered[offset:end] if name else []):
                    numbered_samples.append((row, name, group_position, repeat, kind))
                entries.append({"name": name, "repeats": repeats})
                offset = end
        if numbering is not None or capture_numbering is not None:
            if not numbered_samples:
                raise AnalysisError("analysis_sample_names_required", "请先录入至少一个有效样号", status_code=422)
            ordered = [item[0] for item in numbered_samples]
        snapshot_samples: list[dict[str, Any]] = []
        # Recheck previously imported records even when an internal caller starts
        # a new calculation without the interactive F5/F6 workflow.
        layouts = AcquisitionService.analysis_legacy_layouts(db, [row['id'] for row in ordered])
        if layouts:
            from ..devices import DeviceService
            geometry = self.methods.bind_geometry(db, conditions)
            drift = DeviceService.current_ccd_drift_um(db)
            for layout in layouts:
                self.check_legacy_layout(geometry, layout, lines, drift)
        required_bands = set()
        if len({turn.get('angle_deg') for turn in conditions.get('angle_exposures') or []}) > 1:
            try:
                plan = self.methods.sample_plan(db, selected_version_id)['plan']
            except MethodDomainError as exc:
                raise AnalysisError(exc.code, exc.message, details=exc.details) from exc
            required_bands = {(turn['turn_index'], turn['angle_deg'], line['ccd_index'])
                              for turn in plan for line in turn['lines']}
        for position, row in enumerate(ordered):
            try:
                band_rows = AcquisitionService.band_metadata(db, row['id'])
            except AcquisitionError as exc:
                raise AnalysisError(exc.code, exc.message, details=exc.details) from exc
            if not band_rows:
                raise AnalysisError(
                    "analysis_sample_bands_missing", "采集样品没有固化谱带", details={"sample_id": row["id"]}
                )
            if required_bands:
                actual = {(band.get('turn_index'), band.get('angle_deg'), band['ccd_index']) for band in band_rows}
                if missing := required_bands - actual:
                    raise AnalysisError('analysis_sample_turn_incomplete', '样品缺少方法要求的转角或 CCD 谱带',
                                        details={'sample_id': row['id'], 'missing_bands': sorted(missing)})
            snapshot_samples.append(
                {
                    "id": row["id"],
                    "name": names[position] if names is not None else row["sample_name"],
                    "result_sha256": row["result_sha256"],
                    "bands": [dict(item) for item in band_rows],
                }
            )
            saved_positions = AcquisitionService.saved_line_positions(db, row['id'])
            if row['number_position'] is not None:
                snapshot_samples[-1].update(number_group=row['number_group'], number_position=row['number_position'])
            if saved_positions:
                snapshot_samples[-1]['saved_line_positions'] = saved_positions
            if numbered_samples:
                _, name, group_position, repeat, kind = numbered_samples[position]
                snapshot_samples[-1].update(name=name, sample_group_position=group_position,
                                            numbered_repeat_index=repeat, numbered_kind=kind)
                if capture_numbering and row['number_position'] is None:
                    snapshot_samples[-1]['numbered_management_sample'] = bool(row['management_sample'])
            else:
                # 只冻结本次分析的身份差异，保留采集原件以及按任务分组的重复序号。
                kind = _analysis_sample_kind(row, snapshot_samples[-1]["name"], standards)
                if kind != row["sample_kind"]:
                    snapshot_samples[-1]["numbered_kind"] = kind
            fixed = snapshot_samples[-1]
            if previous is not None:
                old = prior[row['id']]
                if old['result_sha256'] != row['result_sha256']:
                    raise AnalysisError('analysis_list_changed', '采集样品内容已变化，请核对原始数据', status_code=409)
                for key in ('numbered_kind', 'numbered_management_sample', 'number_group', 'number_position',
                            'sample_name_original', 'capture_name', 'acquisition_task_id'):
                    fixed.pop(key, None)
                    if key in old:
                        fixed[key] = old[key]
            if row['number_position'] is not None or row['post_named'] or fixed['name'] != row['sample_name']:
                fixed.update(sample_name_original=row['sample_name_original'], capture_name=row['sample_name'],
                             acquisition_task_id=row['task_id'])
        # 快照保存方法内容哈希与每条谱带哈希，后续可核对本次分析实际使用的输入。
        snapshot = {
            "method_version_id": version.version_id,
            "method_content_sha256": version.content_sha256,
            "profile": profile,
            "samples": snapshot_samples,
        }
        if legacy_line_map:
            snapshot["legacy_line_map"] = legacy_line_map
        if numbering is not None:
            snapshot["sample_numbering"] = {"source_sample_ids": sample_ids, "entries": entries}
        elif capture_numbering is not None:
            snapshot['sample_numbering'] = capture_numbering
        return ordered, version, lines, profile, snapshot_samples, snapshot
