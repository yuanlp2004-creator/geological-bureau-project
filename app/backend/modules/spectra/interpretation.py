"""Read-only line calibration and concentration previews for the selected record."""

from __future__ import annotations

import hashlib
import struct
from typing import Any

from ..spectrum_calibration import LegacyLineLocator
from ..spectrum_migration import SpectrumSources
from ..wavelength import ccd_left_step, wavelength_or_none as _wave
from .decoding import decode_raw
from .records import SpectrumRecords, checked_legacy_locator
from .values import SpectrumViewerError, _json, parse_record_id


class SpectrumInterpretation:
    def __init__(self, records: SpectrumRecords):
        self.records = records
        self.database = records.database

    def calibrate(self, record_id: str, ccd: int, scope: str, interval: tuple[int, int] | None,
                  *, prior_positions: dict[str, int] | None = None, method_version_id: int | None = None) -> dict:
        from functools import cache
        from ..acquisition import AcquisitionError, AcquisitionService
        from ..methods import MethodDomainError, MethodService
        from ..postprocessing import prepared_working_layout
        from ..spectral_lines import reference_baseline
        from ..spectrum_calibration import acquired_locations, correct_workbench_positions, legacy_location, locate_peaks
        from ..spectrum_observation import acquired_exposure_frames, legacy_exposure_source, LegacyObservationError

        kind, identifier = parse_record_id(record_id)
        if kind == 'result':
            raise SpectrumViewerError('spectrum_raw_required', '校线需要 CCD 谱图', status_code=422)
        methods = MethodService(self.database)
        if kind in {'raw', 'dispersion'}:
            if kind == 'raw':
                with self.database.read() as db:
                    row = SpectrumSources(db).trace(identifier, burn=True, dark=True)
                if row is None:
                    raise SpectrumViewerError('spectrum_record_not_found', '谱图记录不存在')
                working = prepared_working_layout(self.database, row['source_sha256'])
                layout = (working or _json(row['layout_json'], {})) | {
                    'ccd_count': row['ccd_count'], 'points_per_ccd': row['points_per_ccd']
                }
                if not 0 <= ccd < row['ccd_count']:
                    raise SpectrumViewerError('spectrum_ccd_invalid', 'CCD 超出原始积分布局', status_code=422)
                source = cache(lambda: legacy_exposure_source(row))
            else:
                start, end = interval or (None, None)
                active = self.records.get(record_id, ccd=ccd, exposure_start=start, exposure_end=end)
                layout = active['layout']
            version = methods.current().get('referenced_version')
            if kind == 'raw' and method_version_id is not None and (version or {}).get('id') != method_version_id:
                raise SpectrumViewerError('spectrum_calibration_method_changed', '当前方法已切换，请重新打开谱图后校线', status_code=409)
            if version is None and scope == 'reference' and layout.get('reference_wavelength_nm'):
                wave = layout['reference_wavelength_nm']
                version = {'lines': [reference_baseline({
                    'reference_wavelength_nm': wave, 'actual_reference_wavelength_nm': wave
                }) | {'reference_baseline': True}]}
            if version is None:
                raise SpectrumViewerError('spectrum_calibration_method_required', '请先打开已发布的光谱方法', status_code=422)
            lines = version['lines']

            legacy = None
            if kind == 'raw' and row['format'] in {'cmt', 'cdt', 'edt'}:
                if 'conditions' in version:
                    with self.database.read() as db:
                        legacy = checked_legacy_locator(db, methods, layout, version['conditions'], lines=lines,
                            label=f'（版本 {version["version"]}）', error_code='spectrum_calibration_layout_incompatible')
                else:
                    # F5 may use the file's own reference if no method is open.
                    legacy = LegacyLineLocator(layout, {})

            def locate(line):
                if legacy:
                    return legacy.slot(line)
                return legacy_location(layout, line.get('actual_wavelength_nm') or line['wavelength_nm'])

            def values_for(slot, exposure):
                start, end = exposure or (None, None)
                if kind == 'raw':
                    if row['burn_adcs_blob']:
                        try:
                            frames = source()(slot)
                            return frames.mean(*(exposure or (1, len(frames.burns))))
                        except LegacyObservationError as exc:
                            raise SpectrumViewerError('spectrum_calibration_frames_invalid', str(exc), status_code=422) from exc
                    data = decode_raw(row, ccd=slot, detail='summary', phase='burn', frame=0, exposure_start=start,
                                     exposure_end=end, working_layout=working, verify_source=True)
                else:
                    data = active if slot == ccd else self.records.get(record_id, ccd=slot, exposure_start=start, exposure_end=end)
                return [point['value'] for point in data['ccd']['points']]

            def wavelength_at(slot, point):
                index = (layout.get('ccd_indices') or list(range(layout['ccd_count'])))[slot]
                step = ccd_left_step(index, layout['points_per_ccd'], layout.get('gap_points', [])) + point
                return _wave(step, layout.get('ws_cof', []))
        else:
            acquisition = AcquisitionService(self.database)
            try:
                snapshot = acquisition.spectrum_snapshot(identifier, include_frames=interval is not None)
                with self.database.read() as connection:
                    version_id = snapshot['sample'].get('method_version_id')
                    version = methods.bind_snapshots(connection).by_id(version_id, published_only=True) if version_id else None
                    if version is None:
                        raise SpectrumViewerError('spectrum_calibration_method_required', '该采集记录没有已发布的方法版本', status_code=422)
                    lines = version.print_version()['lines']
                    positions = {}
                    legacy = None
                    capture = snapshot.get('capture_turn')
                    if capture:
                        locations = {line['id']: (slot, line['point_index']) for line in capture['lines']
                                     for slot, band in enumerate(snapshot['bands']) if band['ccd_index'] == line['ccd_index']}
                    elif not snapshot.get('turns'):
                        conditions = version.payload['conditions']
                        locator = methods.bind_geometry(connection, conditions)
                        source = _json(snapshot['sample'].get('simulator_json'), {})
                        legacy = LegacyLineLocator.for_sample(source, conditions, locator)
                        if legacy:
                            positions = {line['id']: legacy.detector(line) for line in lines}
                        else:
                            positions = {line['id']: locator.locate(line.get('actual_wavelength_nm') or line['wavelength_nm'])
                                         for line in lines}
                    if not capture:
                        locations = acquired_locations(snapshot, positions)
                bands = snapshot['bands']
                if not 0 <= ccd < len(bands):
                    raise SpectrumViewerError('spectrum_ccd_invalid', 'CCD 超出实际采集布局', status_code=422)
                slots = {slot for slot, band in enumerate(bands) if band.get('turn_index') == bands[ccd].get('turn_index')}
                lines = [line for line in lines if line['id'] in locations and locations[line['id']][0] in slots]
            except (AcquisitionError, MethodDomainError) as exc:
                raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc

            def locate(line):
                return locations.get(line['id'])

            def values_for(slot, exposure):
                if not exposure:
                    return bands[slot]['mean_points']
                try:
                    return acquired_exposure_frames(snapshot, slot).mean(*exposure)
                except LegacyObservationError as exc:
                    raise SpectrumViewerError('spectrum_calibration_frames_invalid', str(exc), status_code=422) from exc

            def wavelength_at(slot, point):
                if capture and capture['geometry']:
                    geometry = capture['geometry']
                    index = bands[slot]['ccd_index']
                    step = ccd_left_step(index, geometry['points_per_ccd'], geometry['gap_points'])
                    return _wave(step + point, geometry['ws_cof'])
                if legacy:
                    index = bands[slot]['ccd_index']
                    step = ccd_left_step(index, legacy.layout['points_per_ccd'], legacy.layout.get('gap_points', []))
                    return _wave(step + point + legacy.offset, legacy.layout['ws_cof'])
                wavelengths = bands[slot].get('wavelengths_nm')
                return wavelengths[point] if wavelengths else None

        lines = [line for line in lines if line.get('enabled')]
        if not lines or (scope == 'reference' and not any(line.get('reference_baseline') for line in lines)):
            raise SpectrumViewerError('spectrum_calibration_lines_missing', '当前谱图没有可校正的参考线或方法谱线', status_code=422)

        if prior_positions is not None:
            corrected = correct_workbench_positions(lines, locate, values_for, reference_only=scope == 'reference',
                                                    prior_positions=prior_positions, interval_for=lambda _: interval)
        else:
            if scope == 'reference':
                lines = [line for line in lines if line.get('reference_baseline')]
            corrected = [(line, target, peak, peak is not None)
                         for line, target, peak in locate_peaks(lines, locate, values_for, lambda _: interval)]
        positions = []
        for line, target, peak, found in corrected:
            slot, expected = target if target else (None, None)
            wavelength = wavelength_at(slot, peak) if peak is not None else None
            positions.append({'id': line['id'], 'element': line['element'], 'reference': bool(line.get('reference_baseline')),
                              'ccd': slot, 'point': peak, 'wavelength_nm': wavelength,
                              'offset_points': peak - expected if peak is not None else None,
                              'reference_shift': line['wavelength_nm'] - wavelength
                              if found and wavelength is not None and line.get('reference_baseline') else None,
                              **({'found': found, 'expected_point': expected} if prior_positions is not None else {})})
        return {'positions': positions}

    def concentrations(self, record_id: str) -> dict[str, Any]:
        from functools import cache

        from ..acquisition import AcquisitionError, AcquisitionService
        from ..analysis import AnalysisError, AnalysisService
        from ..methods import MethodService
        from ..postprocessing import prepared_working_layout
        from ..spectrum_observation import LegacyObservationError, legacy_exposure_source

        kind, _, number = record_id.partition(":")
        try:
            identifier = int(number)
        except ValueError:
            identifier = 0
        if kind not in {"raw", "sample"} or identifier <= 0:
            raise SpectrumViewerError("spectrum_concentration_record_invalid", "请选择一条样品谱图记录", status_code=422)

        methods = MethodService(self.database)
        analysis = AnalysisService(self.database, methods=methods)
        try:
            if kind == "sample":
                sample = AcquisitionService(self.database).spectrum_snapshot(identifier)["sample"]
                if sample["task_kind"] != "sample":
                    raise SpectrumViewerError("spectrum_concentration_record_invalid", "请选择一条样品谱图记录", status_code=422)
                return analysis.concentration_preview(sample["method_version_id"], sample_id=identifier)

            with self.database.read() as db:
                row = SpectrumSources(db).get(identifier)
            if row is None:
                raise SpectrumViewerError("spectrum_record_not_found", "谱图记录不存在")
            if row["format"] not in {"cdt", "cmt"}:
                raise SpectrumViewerError("spectrum_concentration_record_invalid", "请选择一条样品谱图记录", status_code=422)

            layout = _json(row["layout_json"], {}) | (prepared_working_layout(self.database, row["source_sha256"]) or {})
            point_count = row["points_per_ccd"]
            version_id, legacy, warning = self._legacy_concentration_method(methods, layout)

            def locate(line):
                target = legacy.detector(line)
                return (None, *target) if target is not None else None

            source = cache(lambda: legacy_exposure_source(row))

            @cache
            def frames(ccd):
                return source()(ccd)

            def values_for(_turn, physical_ccd, interval):
                ccd = legacy.indices.index(physical_ccd)
                if row["burn_adcs_blob"]:
                    try:
                        exposure = frames(ccd)
                        return exposure.mean(*(interval or (1, len(exposure.burns))))
                    except LegacyObservationError as exc:
                        raise AnalysisError("spectrum_concentration_frames_invalid", str(exc)) from exc
                if interval is not None:
                    raise AnalysisError("spectrum_concentration_frames_missing", "谱图只有平均强度，无法按方法的曝光区间计算")
                mean = row["mean_blob"] or b""
                if not mean:
                    return []
                if len(mean) != row["ccd_count"] * point_count * 4 or (
                    row["mean_sha256"] and hashlib.sha256(mean).hexdigest() != row["mean_sha256"]
                ):
                    raise AnalysisError("spectrum_concentration_mean_invalid", "谱图平均强度校验失败")
                return list(struct.unpack_from(f"<{point_count}f", mean, ccd * point_count * 4))

            preview = analysis.concentration_preview(version_id, source=(locate, values_for))
            return {**preview, 'method_notice': warning} if warning else preview
        except (AcquisitionError, AnalysisError) as exc:
            raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc

    def _legacy_concentration_method(self, methods, layout: dict[str, Any]) -> tuple[int, LegacyLineLocator, str | None]:
        current_id = (methods.current().get('referenced_version') or {}).get('id')
        with self.database.read() as db:
            current = methods.bind_snapshots(db).by_id(current_id, published_only=True) if current_id else None
            if current is None or current.method.status == 'deleted':
                raise SpectrumViewerError('spectrum_concentration_method_required',
                                          '请先在「光谱方法」打开已发布的方法，再展开记录查看参考含量', status_code=422)
            label = f'{current.method.name}（版本 {current.version}）'
            legacy = checked_legacy_locator(db, methods, layout, current.payload['conditions'], lines=current.print_version()['lines'],
                                           label=label, error_code='spectrum_concentration_layout_incompatible')
            legacy_id = layout.get('legacy_method_id') or None
            current_legacy_id = current.payload.get('legacy_migration', {}).get('legacy_method_id')
            notice = (f'记录的旧方法编号为 {legacy_id}，参考含量按当前打开的方法估算。'
                      if legacy_id is not None and str(legacy_id) != str(current_legacy_id) else None)
            return current.version_id, legacy, notice
