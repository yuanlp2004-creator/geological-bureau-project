"""Resolve immutable source records, captured spectra and per-point raw evidence."""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from typing import Any

from ...db import Database
from ..integrations import DamagedFrame, IntegrationTrace, MissingFrames
from ..result_migration import ResultSources
from ..spectrum_calibration import LegacyLineLocator
from ..spectrum_migration import SpectrumSources
from ..wavelength import ccd_left_step, wavelength_or_none as _wave
from .catalog import SpectrumCatalog
from .decoding import decode_raw, decode_result_matrix
from .values import SpectrumViewerError, _json, parse_record_id


def checked_legacy_locator(db, methods, layout, conditions, *, lines, label, error_code) -> LegacyLineLocator:
    """Use the same CCD and dispersion limits for drawing, peak finding and preview."""
    from ..devices import DeviceService
    from ..methods import MethodDomainError

    try:
        geometry = methods.bind_geometry(db, conditions)
    except MethodDomainError as exc:
        raise SpectrumViewerError(error_code, f'当前方法 {label} 的色散布局不可用。{exc.message}',
                                  status_code=422) from exc
    check = geometry.check_legacy_layout(layout, allow_drift_um=DeviceService.current_ccd_drift_um(db),
                                         allow_subset=True, lines=lines)
    if check.reason:
        reason = {
            'ccd_layout': 'CCD 参数不同',
            'dispersion_missing': '缺少色散曲线',
            'dispersion_slope': '色散曲线斜率超限',
            'dispersion_offset': '色散曲线偏移超限',
        }[check.reason]
        raise SpectrumViewerError(error_code,
            f'当前方法 {label} 与该记录的 CCD 或色散布局不相容（{reason}），请打开适用的已发布方法。',
            status_code=422, details={'reason': check.reason})
    return LegacyLineLocator(layout, conditions)


def _sample_band_frames(snapshot: dict, band: dict, phase: str) -> list[dict]:
    # 独立转角各自拥有一个任务，只有共用采集任务的多转角谱带需要按转角再筛选帧。
    turn_index = band.get("turn_index")
    return [row for row in snapshot["frames"]
            if row["ccd_index"] == band["ccd_index"] and row["phase"] == phase
            and (turn_index is None or row.get("turn_index") == turn_index)]


class SpectrumRecords:
    def __init__(self, database: Database):
        self.database = database

    def _dispersion(self, identifier: int, *, ccd: int, detail: str, phase: str, frame: int,
                    exposure_start: int | None, exposure_end: int | None) -> dict[str, Any]:
        from ..dispersion import DispersionError, DispersionService

        service = DispersionService(self.database)
        try:
            snapshot = service.spectrum_snapshot(identifier, ccd)
        except DispersionError as exc:
            raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
        record, layout = snapshot["record"], snapshot["layout"]
        physical_ccd = layout["ccd_indices"][ccd]
        left_step = ccd_left_step(physical_ccd, layout["points_per_ccd"], layout["gap_points"])

        def points(values):
            return [{"point_index": index, "step": left_step + index, "value": value,
                     "wavelength_nm": _wave(left_step + index, layout["ws_cof"])}
                    for index, value in enumerate(values)]

        burn_count = record["frame_count"]
        start = exposure_start if exposure_start is not None else 1
        end = exposure_end if exposure_end is not None else burn_count
        if (exposure_start is None) != (exposure_end is None) or not 1 <= start <= end <= burn_count:
            raise SpectrumViewerError("spectrum_exposure_invalid", "曝光区间超出保存帧范围", status_code=422)
        try:
            observation = service.observation_spectrum(identifier, physical_ccd, start, end, snapshot=snapshot)
        except DispersionError as exc:
            raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
        values = observation['points']
        ccd_data = {"position": ccd, "index": physical_ccd, "points": points(values)}
        frame_detail = None
        if detail == "frame":
            if phase not in {"burn", "dark"}:
                raise SpectrumViewerError("spectrum_phase_invalid", "阶段必须是 burn 或 dark", status_code=422)
            frames = [row for row in snapshot["frames"] if row["phase"] == phase]
            if not 0 <= frame < len(frames) or frames[frame]["frame_index"] != frame:
                raise SpectrumViewerError("spectrum_frame_invalid", "所选色散原始帧不存在", status_code=422)
            frame_detail = {"phase": phase, "index": frame, "frame_count": len(frames),
                            "ccd": {**ccd_data, "points": points(frames[frame]["points"])}}
        turn = record["condition"].get("capture_turn") or {}
        return {
            "id": f"dispersion:{identifier}", "kind": "raw", "format": "dispersion",
            "source_sha256": record["source_sha256"], "record_index": identifier, "sample_name": record["name"],
            "band_name": observation['label'], "measure_time": record["completed_at"], "angle_deg": turn.get("angle_deg"),
            "layout": layout, "ccd": ccd_data, "frame_detail": frame_detail,
            "exposure_segment": {"start": start, "end": end, "count": end - start + 1},
            "ignition": {"pre_burn": record["pre_excitation_seconds"], "burn_cyc": record["sampling_period_seconds"],
                         "dark_cyc": record["sampling_period_seconds"], "burn_count": burn_count,
                         "dark_count": record["dark_frame_count"]},
        }

    def _sample(
        self,
        identifier: int,
        *,
        ccd: int,
        detail: str,
        phase: str,
        frame: int,
        exposure_start: int | None,
        exposure_end: int | None,
        snapshot: dict | None = None,
        intensity_mode: str = 'stored',
        reference_offset_points: int = 0,
    ) -> dict[str, Any]:
        from ..acquisition import AcquisitionService, AcquisitionError

        try:
            if snapshot is None:
                snapshot = AcquisitionService(self.database).spectrum_snapshot(
                    identifier, band_position=ccd,
                    include_frames=detail == "frame" or exposure_start is not None or exposure_end is not None,
                )
        except AcquisitionError as exc:
            raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
        sample, bands = snapshot["sample"], snapshot["bands"]
        capture = snapshot.get('capture_turn') or {}
        source = _json(sample.get('simulator_json'), {})
        source_layout = source.get('source_layout')
        saved_offset = 0
        observation_lines = []
        if snapshot.get('turns'):
            observation_lines = [{**line, 'turn_index': turn['turn_index'], 'angle_deg': turn['angle_deg'],
                'exposure_start_frame': line['exposure_interval'][0] if line['exposure_interval'] else None,
                'exposure_end_frame': line['exposure_interval'][1] if line['exposure_interval'] else None}
                for turn in snapshot['turns']['plan'] for line in turn['lines']]
        elif capture:
            source_layout = capture['geometry']
            observation_lines = [{key: line.get(key) for key in
                ('id', 'element', 'line_type', 'wavelength_nm', 'ccd_index', 'point_index')}
                for line in capture['lines']]
        elif sample.get('method_version_id'):
            from ..methods import MethodService
            methods = MethodService(self.database)
            with self.database.read() as connection:
                version = methods.bind_snapshots(connection).by_id(sample['method_version_id'], published_only=True)
                if version:
                    conditions = version.payload['conditions']
                    locator = methods.bind_geometry(connection, conditions)
                    legacy = LegacyLineLocator.for_sample(source, conditions, locator)
                    if legacy:
                        source_layout, saved_offset = legacy.layout, legacy.offset
                    elif sample['task_kind'] == 'evaporation' and not source_layout:
                        source_layout = locator.prepared_layout()
                    for item in version.print_version()['lines']:
                        wave = item.get('actual_wavelength_nm') or item['wavelength_nm']
                        position = legacy.detector(item) if legacy else locator.locate(wave)
                        observation_lines.append({key:item.get(key) for key in ('id','element','line_type','wavelength_nm','exposure_start_frame','exposure_end_frame')} |
                            {'ccd_index':position.ccd_index if position else None, 'point_index':int(round(position.point)) if position else None})
        # The evaporation workbench can temporarily move its reference line.
        # Keep the original detector index and integration frames for every output.
        if sample['task_kind'] == 'evaporation':
            saved_offset += reference_offset_points
        if not 0 <= ccd < len(bands):
            raise SpectrumViewerError(
                "spectrum_ccd_invalid", "CCD 超出实际采集布局", status_code=422, details={"ccd_count": len(bands)}
            )
        band = bands[ccd]
        angle = band.get('angle_deg', capture.get('angle_deg'))
        physical_index = int(band['ccd_index'])
        left_step = ccd_left_step(physical_index, len(band['mean_points']), source_layout.get('gap_points', [])) if source_layout else 0
        points = lambda values: [
            {"point_index": index, "step": left_step + index,
             "wavelength_nm": band['wavelengths_nm'][index] if band.get('wavelengths_nm') else _wave(left_step + index + saved_offset, source_layout.get('ws_cof', [])) if source_layout else None, "value": value}
            for index, value in enumerate(values)
        ]
        values = band["mean_points"]
        frames = [row for row in _sample_band_frames(snapshot, band, phase) if row.get("points")]
        frame_detail = None
        exposure = None
        if detail == "frame" or exposure_start is not None or exposure_end is not None:
            if not frames:
                raise SpectrumViewerError(
                    "spectrum_frames_unavailable", "该样品未保存此阶段的完整原始帧，仅可查看固化均值", status_code=409
                )
            if any(row['damaged'] or len(row['points']) != len(values) for row in frames):
                raise SpectrumViewerError('spectrum_frame_integrity_failed', '原始帧损坏或与 CCD 布局不一致', status_code=409)
            if detail == "frame":
                if not 0 <= frame < len(frames):
                    raise SpectrumViewerError("spectrum_frame_invalid", "帧序号超出范围", status_code=422)
                frame_detail = {
                    "phase": phase,
                    "index": frame,
                    "frame_count": len(frames),
                    "ccd": {"position": ccd, "index": band["ccd_index"], "points": points(frames[frame]["points"])},
                }
            else:
                if (
                    exposure_start is None
                    or exposure_end is None
                    or not 1 <= exposure_start <= exposure_end <= len(frames)
                ):
                    raise SpectrumViewerError("spectrum_exposure_invalid", "曝光区间超出保存帧范围", status_code=422)
                if intensity_mode == 'legacy_2_0_2' and phase == 'burn':
                    try:
                        with self.database.read() as db:
                            values = AcquisitionService.interval_band(db, identifier, physical_index,
                                (exposure_start, exposure_end), turn_index=band.get('turn_index'),
                                allow_single_frame=True)['points']
                    except AcquisitionError as exc:
                        raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
                else:
                    chosen = frames[exposure_start - 1 : exposure_end]
                    values = [sum(row["points"][i] for row in chosen) / len(chosen) for i in range(len(values))]
                exposure = {"start": exposure_start, "end": exposure_end, "count": exposure_end - exposure_start + 1}
        return {
            "id": f"sample:{identifier}",
            "kind": "sample",
            "intensity_mode": intensity_mode if exposure and phase == "burn" else "stored",
            "format": "acquisition",
            "source_sha256": sample["result_sha256"],
            **({"compensation_notice": sample["compensation_notice"]} if sample.get("compensation_notice") else {}),
            "record_index": identifier,
            "observation_lines": [line for line in observation_lines if line.get('turn_index') == band.get('turn_index')],
            "sample_name": sample["sample_name"],
            "sample_name_original": sample.get("sample_name_original"),
            **({'band_name': sample['capture_band_name']} if sample.get('capture_band_name') is not None else {}),
            **{key: sample[key] for key in ('task_id', 'task_name', 'task_kind', 'repeat_index', 'method_id', 'method_version')},
            "storage_mode": band['storage_mode'],
            "measure_time": source.get('measure_time') or sample["completed_at"],
            "angle_deg": angle,
            "turn_index": band.get('turn_index', capture.get('turn_index')),
            "coordinate_system": f"ccd_pixel:{band['ccd_index']}" + (f":angle:{angle:g}" if angle is not None else ''),
            "layout": {"ccd_count": len(bands), "ccd_indices": [item['ccd_index'] for item in bands],
                       'band_labels': [f"{item['angle_deg']:g}° · CCD {item['ccd_index'] + 1}" if 'angle_deg' in item else f"CCD {item['ccd_index'] + 1}" for item in bands],
                       'band_turn_indices': [item.get('turn_index', capture.get('turn_index')) for item in bands],
                       "points_per_ccd": len(values), "point_width_um": snapshot['point_width_um']},
            "ignition": {
                "pre_burn": sample["pre_excitation_seconds"],
                "burn_cyc": sample["burn_cycle_seconds"],
                "dark_cyc": sample["dark_cycle_seconds"],
                "burn_count": source.get("source_frame_count", sample["burn_frame_count"]),
                "dark_count": sample["dark_frame_count"],
            },
            "ccd": {"position": ccd, "index": band["ccd_index"], "points": points(values)},
            "frame_detail": frame_detail,
            "exposure_segment": exposure,
        }

    def get(
        self,
        record_id: str,
        *,
        ccd: int = 0,
        line: int = 0,
        detail: str = "summary",
        phase: str = "burn",
        frame: int = 0,
        exposure_start: int | None = None,
        exposure_end: int | None = None,
        intensity_mode: str = "stored",
        verify_source: bool = False,
        reference_offset_points: int = 0,
        method_version_id: int | None = None,
        connection=None,
    ) -> dict[str, Any]:
        if intensity_mode not in {'stored','legacy_2_0_2'}:
            raise SpectrumViewerError('spectrum_intensity_mode_invalid','强度显示口径无效',status_code=422)
        kind, identifier = parse_record_id(record_id)
        if detail not in {"summary", "frame"}:
            raise SpectrumViewerError("spectrum_detail_invalid", "detail must be summary or frame", status_code=422)
        if kind == "dispersion":
            return self._dispersion(identifier, ccd=ccd, detail=detail, phase=phase, frame=frame,
                                    exposure_start=exposure_start, exposure_end=exposure_end)
        if kind == "sample":
            result = self._sample(
                identifier,
                ccd=ccd,
                detail=detail,
                phase=phase,
                frame=frame,
                exposure_start=exposure_start,
                exposure_end=exposure_end,
                intensity_mode=intensity_mode,
                reference_offset_points=reference_offset_points,
            )
            with self.database.read() as db:
                return SpectrumCatalog.numbered_record(db, result)
        with (self.database.read() if connection is None else nullcontext(connection)) as db:
            if kind == "raw":
                interval = exposure_start is not None or exposure_end is not None
                legacy_mean = intensity_mode == 'legacy_2_0_2' and detail != 'frame'
                row = SpectrumSources(db).trace(identifier, burn=legacy_mean or interval or (detail == 'frame' and phase == 'burn'),
                                    dark=legacy_mean or (detail == 'frame' and phase == 'dark'))
                if row is None:
                    raise SpectrumViewerError("spectrum_record_not_found", "Spectrum record was not found")
                from ..postprocessing import prepared_working_layout
                working_layout = prepared_working_layout(self.database, row['source_sha256'], connection=db)
                notice = None
                observation_lines = None
                if method_version_id and row['format'] in {'cmt', 'cdt', 'edt'}:
                    from ..methods import MethodService
                    methods = MethodService(self.database)
                    method = methods.bind_snapshots(db).by_id(method_version_id, published_only=True)
                    observation_lines = []
                    legacy = None
                    if method is None or method.method.status == 'deleted':
                        notice = '所选方法版本不可用。'
                    else:
                        layout = (working_layout or _json(row['layout_json'], {})) | {
                            'ccd_count': row['ccd_count'], 'points_per_ccd': row['points_per_ccd']
                        }
                        try:
                            legacy = checked_legacy_locator(db, methods, layout, method.payload['conditions'],
                                lines=method.print_version()['lines'],
                                label=f'「{method.method.name}」', error_code='spectrum_calibration_layout_incompatible')
                        except SpectrumViewerError as exc:
                            notice = exc.message
                    if legacy is None:
                        reference_offset_points = 0
                        notice += '仅显示文件谱图，未套用当前方法的谱线和校正。'
                    else:
                        reference_offset_points += legacy.offset
                        for line_item in method.print_version()['lines']:
                            if not line_item['enabled']:
                                continue
                            wave = line_item.get('actual_wavelength_nm') or line_item['wavelength_nm']
                            position = legacy.detector(line_item)
                            observation_lines.append({
                                **{key: line_item.get(key) for key in ('id', 'element', 'line_type', 'exposure_start_frame', 'exposure_end_frame')},
                                'theoretical_wavelength_nm': line_item['wavelength_nm'], 'wavelength_nm': wave,
                                'ccd_index': position.ccd_index if position else None, 'point_index': position.point if position else None,
                            })
                        source_method = _json(row['layout_json'], {}).get('legacy_method_id')
                        current_method = method.payload.get('legacy_migration', {}).get('legacy_method_id')
                        if row['format'] in {'cmt', 'cdt'} and source_method is not None and str(source_method) != str(current_method):
                            notice = f'谱文件的旧方法编号为 {source_method}，与当前方法「{method.method.name}」不符。请核对方法后再使用分析读数。'
                result = decode_raw(
                    row,
                    ccd=ccd,
                    detail=detail,
                    phase=phase,
                    frame=frame,
                    exposure_start=exposure_start,
                    exposure_end=exposure_end,
                    intensity_mode=intensity_mode,
                    working_layout=working_layout,
                    reference_offset_points=reference_offset_points,
                    verify_source=verify_source,
                )
                if observation_lines is not None:
                    result["observation_lines"] = observation_lines
                    result["method_compatible"] = legacy is not None
                if notice:
                    result["method_notice"] = notice
                return SpectrumCatalog.numbered_record(db, result)
            row = ResultSources(db).get(identifier)
            if row is None:
                raise SpectrumViewerError("spectrum_record_not_found", "Result matrix was not found")
            return decode_result_matrix(row, line=line)

    def point_details(self, record_id: str, *, ccd: int, point: int | None, reference_offset_points: int = 0,
                      wavelengths_nm: list[float | None] | None = None) -> dict[str, Any]:
        """Verified integrations for one point, or the whole CCD for interactive observation."""

        kind, identifier = parse_record_id(record_id)
        if kind == "dispersion":
            from ..dispersion import DispersionError, DispersionService

            try:
                dispersion = DispersionService(self.database)
                snapshot = dispersion.spectrum_snapshot(identifier, ccd)
                return dispersion.point_details(identifier, snapshot['layout']['ccd_indices'][ccd], point, snapshot=snapshot)
            except DispersionError as exc:
                raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
        if kind == "result":
            raise SpectrumViewerError("spectrum_raw_required", "结果矩阵不包含 CCD 原始积分值", status_code=422)
        if kind == "sample":
            from ..acquisition import AcquisitionService, AcquisitionError

            try:
                snapshot = AcquisitionService(self.database).spectrum_snapshot(identifier, include_frames=True, band_position=ccd)
            except AcquisitionError as exc:
                if exc.code == 'acquisition_frame_integrity_failed':
                    raise SpectrumViewerError('spectrum_frame_integrity_failed', exc.message, status_code=409) from exc
                raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
            record = self._sample(identifier, ccd=ccd, detail='summary', phase='burn', frame=0,
                                  exposure_start=None, exposure_end=None, snapshot=snapshot,
                                  reference_offset_points=reference_offset_points)
        else:
            from ..postprocessing import prepared_working_layout

            with self.database.read() as db:
                raw = SpectrumSources(db).trace(identifier, burn=True, dark=True)
            if raw is None:
                raise SpectrumViewerError("spectrum_record_not_found", "Spectrum record was not found")
            working = prepared_working_layout(self.database, raw['source_sha256'])
            record = decode_raw(raw, ccd=ccd, detail='summary', phase='burn', frame=0,
                               exposure_start=None, exposure_end=None, working_layout=working, reference_offset_points=reference_offset_points)
        point_values = record['ccd']['points']
        if not point_values and kind == 'raw':
            layout = record['layout']
            index = record['ccd']['index']
            left = ccd_left_step(index, layout['points_per_ccd'], layout.get('gap_points', []))
            point_values = [{'wavelength_nm': _wave(left + i + reference_offset_points, layout.get('ws_cof', []))}
                            for i in range(layout['points_per_ccd'])]
        count = len(point_values)
        if wavelengths_nm is not None and len(wavelengths_nm) != count:
            raise SpectrumViewerError("spectrum_wavelength_shape_invalid", "波长坐标与当前 CCD 点数不符", status_code=422)
        if wavelengths_nm is None:
            wavelengths_nm = [value.get("wavelength_nm") for value in point_values]
        if point is not None and not 0 <= point < count:
            raise SpectrumViewerError("spectrum_point_invalid", "点位超出当前 CCD", status_code=422)
        ignition = record.get("ignition") or {}
        trace = IntegrationTrace(count, point)
        try:
            for phase in ("burn", "dark"):
                if kind == "sample":
                    frames = sorted(_sample_band_frames(snapshot, snapshot["bands"][ccd], phase),
                                    key=lambda item: item["frame_index"])
                    trace.add_frames(phase, frames, int(snapshot["sample"][f"{phase}_frame_count"]))
                else:
                    trace.add_interleaved(
                        phase, bytes(raw[f"{phase}_adcs_blob"] or b""), int(ignition.get(f"{phase}_count") or 0),
                        raw[f"{phase}_sha256"], ccd=ccd, ccd_count=int(raw["ccd_count"]),
                    )
        except MissingFrames as exc:
            message = "仅保存均值或分时帧不完整，不能生成原始明细" if kind == "sample" else "未保存完整原始分时数据"
            raise SpectrumViewerError("spectrum_frames_unavailable", message, status_code=409) from exc
        except DamagedFrame as exc:
            message = "原始帧损坏或 SHA-256 校验失败" if kind == "sample" else "旧谱图原始帧 SHA-256 校验失败"
            raise SpectrumViewerError("spectrum_frame_integrity_failed", message, status_code=409) from exc
        if not trace:
            raise SpectrumViewerError("spectrum_frames_unavailable", "该记录只有均值，没有原始积分明细", status_code=409)
        with self.database.read() as db:
            record = SpectrumCatalog.numbered_record(db, record)
        name = record.get("sample_name") or (record.get("band_name") if record.get("sample_no") != 0 else None)
        result = {"record_id": record_id, "sample_name": name or record_id,
                  "ccd_index": record["ccd"]["index"],
                  "source_sha256": record["source_sha256"],
                  "pre_excitation_seconds": ignition.get("pre_burn"),
                  "burn_cycle_seconds": ignition.get("burn_cyc"), "dark_cycle_seconds": ignition.get("dark_cyc"),
                  **trace.details()}
        if point is None:
            return result | {"wavelengths_nm": wavelengths_nm}
        result["wavelength_nm"] = wavelengths_nm[point]
        result["sha256"] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        return result
