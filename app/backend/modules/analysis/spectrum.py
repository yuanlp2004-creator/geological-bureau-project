"""Assemble a verified analysis spectrum without changing the frozen measurement input."""

from __future__ import annotations

import hashlib
import json
import struct
from typing import Any

from ..acquisition import AcquisitionError, AcquisitionService
from ..spectral_lines import exposure_interval
from ..spectrum_calibration import legacy_detector_location
from ..wavelength import ccd_left_step, wavelength_or_none
from .errors import AnalysisError
from .inputs import AnalysisInputs
from .repository import AnalysisRepository


def _turn_locations(turns: dict, lines: list[dict], conditions: dict) -> list[dict]:
    """A source line can represent several time windows in a legacy method."""
    interval_lines = {}
    line_types = {line['id']: line['line_type'] for line in lines}
    for line in lines:
        if 'legacy_map_order' in line:
            interval_lines.setdefault(line.get('source_line_id', line['id']), []).append(line)
    locations = [{'id': line['id'], 'element': line['element'], 'wavelength_nm': line['wavelength_nm'],
        'line_type': line_types.get(line['id']),
        'ccd_index': line['ccd_index'], 'point': line['point_index'], 'exposure_interval': line['exposure_interval'],
        'turn_index': turn['turn_index'], 'angle_deg': turn['angle_deg']}
        for turn in turns['plan'] for line in turn['lines']]
    if interval_lines:
        locations = [{**location, 'id': line['id'], 'line_type': line['line_type'],
                      'exposure_interval': exposure_interval(line, conditions)}
                     for location in locations for line in interval_lines.get(location['id'], [])]
    return locations


def _legacy_reference(layout: dict, reference: dict, measured: int | None, override: int | None) -> dict | None:
    theoretical = legacy_detector_location(layout, reference["wavelength_nm"])
    stored = legacy_detector_location(layout, reference.get("actual_wavelength_nm") or reference["wavelength_nm"])
    if not theoretical or not stored or theoretical[0] != stored[0]:
        return None
    real_point = stored[1] if measured is None else measured
    return {
        "line_id": reference["id"], "theoretical_point": theoretical[1],
        "offset_points": theoretical[1] - real_point if override is None else override,
        "coefficients": layout["ws_cof"][:3], "gap_points": layout.get("gap_points", []),
        "points_per_ccd": layout["points_per_ccd"],
    }


def _mean_hash(points: list[float]) -> str:
    return hashlib.sha256(struct.pack(f"<{len(points)}f", *points)).hexdigest()


def _band_key(band: dict, multiple: bool) -> int | tuple[int, int]:
    return (band.get("turn_index", 0), band["ccd_index"]) if multiple else band["ccd_index"]


def _verify_bands(snapshot: dict, fixed: dict, multiple: bool, locator, legacy_reference: dict | None) -> None:
    """Verify the original frame means before applying a display-only exposure interval."""
    expected = {_band_key(item, multiple): item['mean_sha256'] for item in fixed['bands']}
    if {_band_key(band, multiple) for band in snapshot['bands']} != set(expected):
        raise AnalysisError('analysis_band_integrity_failed', '谱图 CCD 集合与分析输入不符')
    for band in snapshot['bands']:
        if _mean_hash(band["mean_points"]) != expected.get(_band_key(band, multiple)):
            raise AnalysisError('analysis_band_integrity_failed', '谱图与分析输入快照哈希不符')
        if legacy_reference:
            ccd = band['ccd_index']
            left = ccd_left_step(ccd, legacy_reference['points_per_ccd'], legacy_reference['gap_points'])
            band['wavelengths_nm'] = [wavelength_or_none(left + point + legacy_reference["offset_points"], legacy_reference['coefficients'])
                                      for point in range(len(band['mean_points']))]
        elif 'wavelengths_nm' not in band:
            band['wavelengths_nm'] = [locator.wavelength_at(band['ccd_index'], point)
                                      for point in range(len(band['mean_points']))]


def _apply_interval(
    db, acquisition: AcquisitionService, sample_id: int, bands: list[dict], multiple: bool,
    interval: tuple[int, int], *, manual: bool, band_position: int | None,
) -> None:
    try:
        if manual:
            if band_position is None or not 0 <= band_position < len(bands):
                raise AnalysisError('analysis_ccd_invalid', '请选择要调整曝光区间的 CCD', status_code=422)
            count = bands[band_position]['observation_frame_count']
            if not 1 <= interval[0] <= interval[1] <= count:
                raise AnalysisError('analysis_observation_interval_invalid', '曝光区间超出当前 CCD 保存的全时帧', status_code=422)
        selected = [bands[band_position]] if manual else bands
        views = {
            _band_key(band, multiple): acquisition.interval_band(
                db, sample_id, band["ccd_index"], interval, turn_index=band.get("turn_index"), allow_single_frame=manual
            ) for band in selected
        }
    except AcquisitionError as exc:
        raise AnalysisError(exc.code, exc.message, status_code=exc.status_code) from exc
    for band in bands:
        key = _band_key(band, multiple)
        if key not in views:
            continue
        band['source_mean_sha256'] = band['mean_sha256']
        band['mean_points'] = views[key]['points']
        band['mean_sha256'] = _mean_hash(band["mean_points"])


def analysis_spectrum(
    repository: AnalysisRepository, run_id: int, sample_position: int, acquisition: AcquisitionService,
    line_id: str | None, *, observation_interval: tuple[int, int] | None, band_position: int | None,
    reference_offset_points: int | None,
) -> dict[str, Any]:
    with repository.database.read() as db:
        # Version, chosen sample, calibration and line results belong to the same read snapshot.
        db.execute("BEGIN")
        run, payload, lines = repository._context(db, run_id)
        locator = repository.methods.bind_geometry(db, payload.get('conditions', {}))
        if lines and 'legacy_map_order' in lines[0]:
            lines = sorted(lines, key=lambda line: line['legacy_map_order'])
        sample = db.execute('SELECT * FROM analysis_run_samples WHERE run_id=? AND position=?',
                            (run_id, sample_position)).fetchone()
        if sample is None:
            raise AnalysisError('analysis_sample_not_found', '运行中不存在该样品', status_code=404)
        locator = AnalysisInputs.sample_geometry(db, sample['acquisition_sample_id'], locator)
        locations = []
        for line in lines:
            position = locator.locate(float(line.get('actual_wavelength_nm') or line['wavelength_nm']))
            if position is not None:
                locations.append({'id': line['id'], 'element': line['element'], 'line_type': line['line_type'],
                                  'wavelength_nm': line['wavelength_nm'],
                                  'ccd_index': position.ccd_index, 'point': position.point,
                                  'exposure_interval': exposure_interval(line, payload.get('conditions', {}))})
        selected_line = next((line for line in lines if str(line['id']) == line_id), None) if line_id else None
        if line_id and selected_line is None:
            raise AnalysisError('analysis_curve_line_not_found', '当前方法中不存在所选谱线', status_code=404)
        fixed = json.loads(run['input_snapshot_json'])['samples'][sample_position]
        reference = next((line for line in lines if line['line_type'] == 'baseline'), None)
        reference_point = None
        if reference and run['calculation_profile'] == 'legacy_2_0_2':
            result = db.execute('SELECT peak_position FROM analysis_line_results WHERE run_id=? AND sample_position=? '
                                'AND line_id=?', (run_id, sample_position, str(reference['id']))).fetchone()
            calibration = json.loads(run['measurement_calibration_json'] or '{}')
            if result:
                reference_point = result['peak_position']
            elif calibration.get('sample_position') == sample_position:
                reference_point = calibration.get('positions', {}).get(str(reference['id']), {}).get('measured_point')
        try:
            snapshot = acquisition.spectrum_snapshot(sample['acquisition_sample_id'], connection=db)
        except AcquisitionError as exc:
            raise AnalysisError(exc.code, exc.message, status_code=exc.status_code) from exc
        multiple = bool((snapshot.get('turns') or {}).get('multiple'))
        source = json.loads(snapshot['sample'].get('simulator_json') or '{}')
        layout = source.get('source_layout') if source.get('source_format') in {'cdt', 'cmt'} else None
        legacy_reference = None
        if layout and reference and run["calculation_profile"] == "legacy_2_0_2":
            legacy_reference = _legacy_reference(layout, reference, reference_point, reference_offset_points)
        _verify_bands(snapshot, fixed, multiple, locator, legacy_reference)
        if snapshot.get("turns"):
            locations = _turn_locations(snapshot["turns"], lines, payload.get("conditions", {}))
        if snapshot.get('capture_turn', {}).get('multiple'):
            raise AnalysisError('analysis_sample_turn_incomplete', '单角记录仅供观察，请选择完整样品摄谱记录')
        # Stored method wavelengths of legacy peers are relative to the reference.
        # Apply its existing shift once, before absolute capture centers replace defaults.
        baseline = next((item for item in locations if item['line_type'] == 'baseline'), None)
        if reference and baseline and run['calculation_profile'] == 'legacy_2_0_2':
            reference_locator = locator
            if snapshot.get('turns'):
                turn = next(t for t in snapshot["turns"]["plan"] if t['turn_index'] == baseline['turn_index'])
                reference_locator = repository.methods.bind_geometry(db, {
                    **payload['conditions'], 'dispersion_calibration_id': turn['dispersion_calibration_id']})
            theory = reference_locator.locate(reference['wavelength_nm'])
            if theory and theory.ccd_index == baseline['ccd_index']:
                shift = round(baseline['point']) - round(theory.point)
                count = reference_locator.prepared_layout()['points_per_ccd']
                for peer in locations:
                    if peer is not baseline and peer.get('turn_index') == baseline.get('turn_index'):
                        point = round(peer['point']) + shift
                        if shift and 0 <= point < count:
                            peer['point'] = point
        saved_positions = fixed.get('saved_line_positions', {})
        source_ids = {line['id']: line.get('source_line_id', line['id']) for line in lines}
        for line in locations:
            source_id = source_ids.get(line['id'], line['id'])
            if source_id != line['id']:
                line['source_line_id'] = source_id
            saved = saved_positions.get(str(source_id))
            if saved and saved['ccd_index'] == line['ccd_index'] and saved['turn_index'] == line.get('turn_index', 0):
                line['point'] = saved['point_index']
        interval = observation_interval or (exposure_interval(selected_line, payload.get('conditions', {})) if selected_line else None)
        for band in snapshot['bands']:
            band['observation_frame_count'] = (snapshot['sample']['burn_frame_count']
                                                if band['storage_mode'] == 'full_interval' else 0)
        if interval is not None:
            _apply_interval(
                db, acquisition, sample["acquisition_sample_id"], snapshot["bands"], multiple, interval,
                manual=observation_interval is not None, band_position=band_position,
            )
        return {'run_id': run_id, 'sample_position': sample_position, 'sample_name': sample['sample_name'],
                **({'compensation_notice': snapshot['sample']['compensation_notice']}
                   if snapshot['sample'].get('compensation_notice') else {}),
                'acquisition_sample_id': sample['acquisition_sample_id'], 'selected_line_id': line_id,
                'exposure_interval': interval, 'bands': snapshot['bands'], 'lines': locations,
                **({'legacy_reference': legacy_reference} if legacy_reference else {})}
