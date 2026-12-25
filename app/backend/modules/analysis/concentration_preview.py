"""Read-only concentration estimates for a single spectrum record."""

import json
import math
from functools import cache

from ..acquisition import AcquisitionError, AcquisitionService
from ..methods import MethodDomainError
from ..spectral_lines import exposure_interval
from ..spectrum_calibration import LegacyLineLocator
from .algorithms import evaluate_curve
from .candidate import calculate_candidate, validate_internal_standard
from .curve_range import curve_range_status
from .curves import fit_standard_points, published_line_curves
from .errors import AnalysisError
from .inputs import AnalysisInputs, calculation_profile
from .rules import _base_curve_points, _operational_lines, internal_standard_diagnostic


def acquired_source(db, methods, version, sample_id):
    conditions = version.payload['conditions']
    lines = _operational_lines(version.payload)
    inputs = AnalysisInputs(methods)
    saved = AcquisitionService.saved_line_positions(db, sample_id)

    @cache
    def fallback():
        source = AcquisitionService.sample_source_metadata(db, sample_id)
        geometry = methods.bind_geometry(db, conditions)
        if source.get('source_format') in {'cdt', 'cmt'} and source.get('source_layout'):
            from ..devices import DeviceService
            inputs.check_legacy_layout(geometry, source['source_layout'], lines, DeviceService.current_ccd_drift_um(db))
        return LegacyLineLocator.for_sample(source, conditions, geometry), geometry

    @cache
    def turn_geometry(calibration_id):
        return methods.bind_geometry(db, {**conditions, 'dispersion_calibration_id': calibration_id})

    def locate(line):
        location = inputs.line_location(db, sample_id, line)
        relative = calculation_profile(conditions) == 'legacy_2_0_2' and line['line_type'] != 'baseline'
        if location:
            turn = location['turn_index']
            shift = inputs.reference_shift(db, sample_id, lines, turn_geometry(location['dispersion_calibration_id']),
                                           location) if relative else 0
            return turn, location["ccd_index"], location["point_index"] + shift
        legacy, geometry = fallback()
        wave = float(line.get("actual_wavelength_nm") or line["wavelength_nm"])
        position = legacy.detector(line) if legacy else geometry.locate(wave)
        shift = inputs.reference_shift(db, sample_id, lines, geometry, None) if relative and not legacy else 0
        return (None, position.ccd_index, position.point + shift) if position is not None else None

    def values_for(turn, ccd, interval):
        return AcquisitionService.interval_band(db, sample_id, ccd, interval, turn_index=turn)["points"]

    return locate, values_for, saved


def calculate_preview(db, version, locate, values_for, saved_positions=None, *, observe_frame=False):
    conditions = version.payload["conditions"]
    profile = calculation_profile(conditions)
    lines = _operational_lines(version.payload)
    curves = {} if observe_frame else published_line_curves(db, version.version_id, profile)
    values_for = cache(values_for)
    locations = {}
    turn_offsets, prior = {}, {}
    indexed_lines = {str(line["id"]): (position, line) for position, line in enumerate(lines)}

    def candidate(line, position, interval, previous):
        identifier = str(line["id"])
        if identifier not in locations:
            locations[identifier] = locate(line)
        target = locations[identifier]
        if target is None:
            raise AnalysisError("analysis_line_outside_ccd", "谱线不在该谱图的 CCD 覆盖范围内")
        turn, ccd, expected = target
        saved = AnalysisInputs._saved_point(saved_positions or {}, identifier, ccd,
                                            {'turn_index': turn} if turn is not None else None)
        values = values_for(turn, ccd, interval)
        if not values:
            raise AnalysisError("analysis_band_missing", "该谱图没有此谱线的有效积分强度")
        offsets = turn_offsets.setdefault(turn, {})

        def measure(target):
            if not observe_frame and target.get("internal_standard_mode") == "line":
                internal_id = str(target.get("internal_standard_line_id"))
                internal = previous.get(internal_id)
                if internal and indexed_lines[internal_id][1]["line_type"] != "internal_standard":
                    internal = None
                validate_internal_standard(target, internal, profile)
            return calculate_candidate(target, lines, 0, position, ccd, expected, values, offsets, previous, profile, None,
                                       fixed_position=saved)

        try:
            measured = measure(line)
        except AnalysisError as exc:
            if exc.code not in {'analysis_internal_standard_missing', 'analysis_frame_internal_peak_missing',
                                'analysis_gaussian_fit_failed'}:
                raise
            # Keep the detector reading even if the divisor and the Gaussian
            # fit both fail. This fallback is never passed to a curve.
            measured = measure({**line, 'peak_mode': 'max_single_point', 'internal_standard_mode': 'none'})
            measured['calculation_error'] = exc
        measured['raw_intensity'] = values[measured['peak_position']]
        # A clipped detector reading cannot be extrapolated, whichever page opened the spectrum.
        if not observe_frame:
            search = measured["intermediates"]["search"]
            if any(v >= 65535 for v in values[search["window_start"]:search["window_end"] + 1]):
                measured["calculation_error"] = AnalysisError("analysis_capture_saturated", "扫描窗口内信号饱和，无法计算含量")
        return measured

    rows = []
    for position, line in enumerate(lines):
        identifier = str(line["id"])
        quantitative = line["line_type"] == "analysis"
        row = {"line_id": identifier, "element": line["element"], "wavelength_nm": line["wavelength_nm"],
               "concentration": None, "unit": line.get("unit") or conditions.get("analysis_unit", ""),
               "decimal_places": line.get("decimal_places", 2), "quantitative_signal": None,
               "curve_source": None, "curve_snapshot_id": None, "message": None, "code": None,
               "ccd_index": None, "point_index": None, "expected_point_index": None,
               "raw_intensity": None, "peak_found": None}
        if quantitative:
            rows.append(row)
        try:
            interval = exposure_interval(line, conditions)
            row['exposure_interval'] = interval
            previous = prior
            internal_error = None
            internal_id = str(line.get("internal_standard_line_id")) if line.get("internal_standard_mode") == "line" else None
            if interval and quantitative and internal_id in indexed_lines:
                internal_position, internal = indexed_lines[internal_id]
                previous = {key: value for key, value in prior.items() if key != internal_id}
                try:
                    previous[internal_id] = candidate(internal, internal_position, interval, prior)
                except (AnalysisError, AcquisitionError, MethodDomainError) as exc:
                    internal_error = exc
            measured = candidate(line, position, interval, previous)
            prior[identifier] = measured
            turn = locations[identifier][0]
            search = measured['intermediates']['search']
            if search["found"] and search["peak"] > 0 and search["peak"] > search["minimum"]:
                turn_offsets[turn][identifier] = measured["peak_position"] - measured["corrected_expected_position"]
            if quantitative:
                found = search['found']
                row.update(ccd_index=measured['ccd_index'], point_index=measured['peak_position'],
                           expected_point_index=measured['corrected_expected_position'],
                           raw_intensity=measured['raw_intensity'], peak_found=found)
                if observe_frame and any(point['value'] >= 65535 and search['window_start'] <= point['point_index'] <= search['window_end']
                                         for point in measured['spectrum_window']):
                    raise AnalysisError('analysis_frame_saturated', '峰位达到 ADC 上限，信号可能饱和')
                if not found:
                    raise AnalysisError('analysis_frame_peak_missing', '扫描窗口内未找到满足方法阈值的峰')
                if observe_frame and internal_id in previous:
                    if not previous[internal_id]['intermediates']['search']['found']:
                        raise AnalysisError('analysis_frame_internal_peak_missing', '内标线未找到满足方法阈值的峰')
                if calculation_error := measured.get('calculation_error'):
                    if internal_error and calculation_error.code == 'analysis_internal_standard_missing' and not observe_frame:
                        raise AnalysisError('analysis_internal_standard_missing', f'内标线不可用：{internal_error.message}')
                    if calculation_error.code != 'analysis_internal_standard_missing' or not observe_frame:
                        raise calculation_error
                if observe_frame:
                    continue
                if line.get("internal_standard_mode") == "background":
                    validate_internal_standard(line, measured, profile)
                signal = row["quantitative_signal"] = measured["quantitative_signal"]
                if curve := curves.get(identifier):
                    fit, coordinate = json.loads(curve["fit_json"]), curve["coordinate_type"]
                    row.update(curve_source="published", curve_snapshot_id=curve["id"])
                else:
                    standards = line.get("standard_points") or []
                    stored = [point for point in standards if point.get("intensity_valid")]
                    points = _base_curve_points(line, [], stored)
                    coordinate = line.get("coordinate_type", "normal")
                    fit = fit_standard_points(points, line.get("fit_mode", "linear"), coordinate, profile)
                    row["curve_source"] = "method_standards"
                value = evaluate_curve(fit, signal, coordinate)
                if not math.isfinite(value):
                    raise AnalysisError("analysis_curve_result_invalid", "拟合结果超出可显示范围")
                row["concentration"] = value
                row.update(curve_range_status(fit, signal, coordinate, value))
                if row.get("range_status") in {"above", "below"}:
                    high = row["range_status"] == "above"
                    row["message"] = "强度高于标准曲线上限" if high else "强度低于标准曲线下限"
                    row["message"] += "，含量为曲线外推估计值"
                    row["code"] = "analysis_curve_out_of_range"
                elif row.get("content_status") in {"above", "below"}:
                    row["message"] = "浓度高于标准点上限" if row["content_status"] == "above" else "浓度低于标准点下限"
                    row["code"] = "analysis_content_out_of_range"
        except (AnalysisError, AcquisitionError, MethodDomainError) as exc:
            row["code"] = exc.code
            row["message"] = ("缺少可用标准曲线，且有效的强度–浓度标准点不足"
                              if exc.code == "analysis_curve_points_insufficient" else exc.message)
            if exc.code in {"analysis_internal_standard_missing", "analysis_frame_internal_peak_missing"}:
                row["message"] = internal_standard_diagnostic(line, lines, exc.message)
        except ArithmeticError:
            row["code"] = "analysis_curve_result_invalid"
            row["message"] = "拟合结果超出可显示范围"
    return {"method_name": version.method.name, "method_version": version.version,
            "calculation_profile": profile, "rows": rows}
