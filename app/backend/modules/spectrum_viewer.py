"""Spectrum viewer application entry and export of the exact displayed records."""

from __future__ import annotations

import csv
import hashlib
import io
import math
from typing import Any

from ..db import Database
from ..serialization import stable_json
from .spectra import (
    SpectrumCatalog, SpectrumInterpretation, SpectrumRecords, SpectrumViewerError,
    decode_result_matrix, point_details_text,
)
from .spectrum_pdf import render_spectrum_pdf, _SPECTRUM_PDF_COLORS
from .spectrum_observation import LegacyObservationError, legacy_observation_points
from .wavelength import wavelength_or_none as _wave

__all__ = ["SpectrumViewerError", "SpectrumViewerService", "point_details_text"]


class SpectrumViewerService:
    """A single read model backs the UI, CSV, print and calibration workflows."""

    def __init__(self, database: Database):
        self.database = database
        self.catalog = SpectrumCatalog(database)
        self.records = SpectrumRecords(database)
        self.interpretation = SpectrumInterpretation(self.records)

    file_group = staticmethod(SpectrumCatalog.file_group)
    decode_result_matrix = staticmethod(decode_result_matrix)
    _result = decode_result_matrix

    @staticmethod
    def first_band_preview(item: dict) -> dict | None:
        """Expose only measured detector points. No persistent ID or method correction yet."""
        layout = item["layout"]
        row = {
            **item, "layout_json": stable_json(layout), "ignition_json": stable_json(item["ignition"]),
            "bad_frame_indices_json": stable_json(item["bad_frame_indices"]),
            "points_per_ccd": layout["points_per_ccd"], "ccd_count": layout["ccd_count"],
        }
        try:
            values, exposure = legacy_observation_points(row, 0)
        except (LegacyObservationError, OverflowError):
            return None
        return {
            "source_sha256": item["source_sha256"], "sample_name": item["sample_name"], "band_id": item["band_id"],
            "ccd_index": layout["ccd_indices"][0], "exposure": exposure, "values": values,
        }

    def list(
        self, *, kind: str = "all", limit: int = 100, angle_deg: float | None = None, offset: int = 0,
        query: str = "", scope: str = "all", group: str = "",
    ) -> list[dict[str, Any]]:
        return self.catalog.list(
            kind=kind, limit=limit, angle_deg=angle_deg, offset=offset, query=query, scope=scope, group=group,
        )

    def sample_numbers(self, group: str) -> dict:
        return self.catalog.sample_numbers(group)

    def save_sample_numbers(self, group: str, revision: str, entries: list[dict], actor_user_id: int, *,
                            preserve_remaining: bool = False) -> dict:
        return self.catalog.save_sample_numbers(
            group, revision, entries, actor_user_id, preserve_remaining=preserve_remaining,
        )

    def files(self, *, scope: str = 'all', kind: str = 'all', query: str = '', angle_deg: float | None = None) -> list[dict]:
        return self.catalog.files(scope=scope, kind=kind, query=query, angle_deg=angle_deg)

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
    ) -> dict[str, Any]:
        return self.records.get(
            record_id, ccd=ccd, line=line, detail=detail, phase=phase, frame=frame,
            exposure_start=exposure_start, exposure_end=exposure_end, intensity_mode=intensity_mode,
            verify_source=verify_source, reference_offset_points=reference_offset_points,
            method_version_id=method_version_id,
        )

    def overlay(self, record_ids: list[str], **options) -> list[dict[str, Any]]:
        if not 2 <= len(record_ids) <= 8 or any(not key.startswith("raw:") for key in record_ids):
            raise SpectrumViewerError("spectrum_overlay_invalid", "请选择 2 至 8 条原始谱图", status_code=422)
        with self.database.read() as db:
            db.execute("BEGIN")
            return [self.records.get(key, connection=db, **options) for key in record_ids]

    def point_details(self, record_id: str, *, ccd: int, point: int | None, reference_offset_points: int = 0,
                      wavelengths_nm: list[float | None] | None = None) -> dict[str, Any]:
        return self.records.point_details(
            record_id, ccd=ccd, point=point, reference_offset_points=reference_offset_points,
            wavelengths_nm=wavelengths_nm,
        )

    def calibrate(self, record_id: str, ccd: int, scope: str, interval: tuple[int, int] | None,
                  *, prior_positions: dict[str, int] | None = None, method_version_id: int | None = None) -> dict:
        return self.interpretation.calibrate(record_id, ccd, scope, interval, prior_positions=prior_positions,
                                             method_version_id=method_version_id)

    def concentrations(self, record_id: str) -> dict[str, Any]:
        return self.interpretation.concentrations(record_id)

    def export_csv(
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
        x_min: float | None = None,
        x_max: float | None = None,
        reference_shift: float = 0.0,
        reference_offset_points: int = 0,
        intensity_mode: str = "stored",
    ) -> tuple[bytes, str, int]:
        if (x_min is None) != (x_max is None) or (x_min is not None and x_max is not None and x_min > x_max):
            raise SpectrumViewerError(
                "spectrum_visible_range_invalid", "x_min and x_max must form an ordered visible range", status_code=422
            )
        record = self.get(
            record_id,
            ccd=ccd,
            line=line,
            detail=detail,
            phase=phase,
            frame=frame,
            exposure_start=exposure_start,
            exposure_end=exposure_end,
            intensity_mode=intensity_mode,
            verify_source=True,
            reference_offset_points=reference_offset_points,
        )
        if record["kind"] in {"raw", "sample"}:
            source_points = (record.get("frame_detail") or {}).get("ccd", {}).get("points") or record["ccd"]["points"]
        else:
            source_points = record["line"]["points"]
        rows: list[dict[str, Any]] = []
        for point in source_points:
            x = point.get("wavelength_nm")
            if x is None:
                x = point.get("step", point.get("x", point["point_index"]))
            x = float(x) + (reference_shift if record["kind"] in {"raw", "sample"} else 0.0)
            if x_min is not None and x_max is not None and not x_min <= x <= x_max:
                continue
            rows.append({**point, "x": x})
        fieldnames = [
            "point_index",
            "x",
            "wavelength_nm",
            "step",
            "value",
            "adc",
            "peak",
            "back",
            "sample_index",
            "repeat_index",
            "sample_name",
        ]
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        content = ("\ufeff" + stream.getvalue()).encode("utf-8")
        return content, hashlib.sha256(content).hexdigest(), len(rows)

    def _capture_interval(self, record, turn_index, start, end):
        """Read a temporary interval from verified acquisition frames, never the stored average."""
        from .acquisition import AcquisitionService, AcquisitionError
        from .acquisition import CaptureObservation

        ccd = record['ccd']['index']
        try:
            with self.database.read() as db:
                db.execute('BEGIN')
                observation = CaptureObservation(AcquisitionService(self.database), db, record['task_id'], turn_index)
                band = observation.exposed_band(record['repeat_index'], ccd, (start, end))
        except AcquisitionError as exc:
            raise SpectrumViewerError(exc.code, exc.message, status_code=exc.status_code) from exc
        if (band.get('sample_id') != record['record_index'] or band.get('ccd_index') != ccd
                or band.get('turn_index') != turn_index or record['turn_index'] not in (None, turn_index)
                or len(band['points']) != len(record['ccd']['points'])):
            raise SpectrumViewerError('spectrum_capture_mismatch', '当前曝光区间与所选谱带不匹配', status_code=409)
        return [point | {'value': value} for point, value in zip(record['ccd']['points'], band['points'], strict=True)]

    def render_visible_pdf(
        self,
        record_id: str,
        *,
        selected_record_ids: list[str],
        ccd: int,
        line: int,
        mode: str,
        reference_shift: float,
        reference_offset_points: int = 0,
        visible_x_min: float,
        visible_x_max: float,
        visible_y_min: float,
        visible_y_max: float,
        frame_phase: str = "burn",
        frame_index: int = 0,
        exposure_start: int | None = None,
        exposure_end: int | None = None,
        priority_record_id: str | None = None,
        print_scope: str = 'visible',
        print_layers: list[str] | None = None,
        print_scale: str = 'fit_long',
        paper: str = 'A4',
        intensity_mode: str = 'stored',
        visible_x_axis: str = 'native',
        capture_turn_index: int | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        if visible_x_min > visible_x_max or visible_y_min > visible_y_max:
            raise SpectrumViewerError(
                "spectrum_visible_range_invalid", "Visible ranges must be ordered", status_code=422
            )
        if mode not in {"mean", "peak", "back", "value", "frame"}:
            raise SpectrumViewerError("spectrum_print_mode_invalid", "Print mode is not supported", status_code=422)
        if (exposure_start is None) != (exposure_end is None):
            raise SpectrumViewerError(
                "spectrum_exposure_invalid", "Exposure interval must include both endpoints", status_code=422
            )

        ordered_ids = list(dict.fromkeys([record_id, *selected_record_ids]))[:8]
        if capture_turn_index is not None and (len(ordered_ids) != 1 or not record_id.startswith('sample:')
                or mode != 'mean' or frame_phase != 'burn' or exposure_start is None or visible_x_axis != 'point_index'):
            raise SpectrumViewerError('spectrum_capture_invalid', '请选择单条摄谱记录及有效曝光区间', status_code=422)
        curves: list[dict[str, Any]] = []
        physical_ccd = ccd
        for index, item_id in enumerate(ordered_ids):
            is_active = item_id == record_id
            detail = "frame" if is_active and mode == "frame" else "summary"
            use_saved_interval = detail == "summary" and capture_turn_index is None
            item_exposure_start = exposure_start if use_saved_interval else None
            item_exposure_end = exposure_end if use_saved_interval else None
            try:
                record = self.get(
                    item_id,
                    ccd=ccd,
                    line=line,
                    detail=detail,
                    phase=frame_phase,
                    frame=frame_index,
                    exposure_start=item_exposure_start,
                    exposure_end=item_exposure_end,
                    intensity_mode=intensity_mode,
                    verify_source=True,
                    reference_offset_points=reference_offset_points,
                )
            except SpectrumViewerError as exc:
                if exc.code != "spectrum_ccd_invalid" or capture_turn_index is not None:
                    raise
                clipped_ccd = max(0, min(ccd, int(exc.details["ccd_count"]) - 1))
                record = self.get(
                    item_id,
                    ccd=clipped_ccd,
                    line=line,
                    detail=detail,
                    phase=frame_phase,
                    frame=frame_index,
                    exposure_start=item_exposure_start,
                    exposure_end=item_exposure_end,
                    intensity_mode=intensity_mode,
                    verify_source=True,
                    reference_offset_points=reference_offset_points,
                )

            coordinates = record.get(
                "coordinate_system", "legacy_wavelength" if record["kind"] == "raw" else "result_index"
            )
            if curves and coordinates != curves[0].get("coordinate_system"):
                raise SpectrumViewerError(
                    "spectrum_overlay_incompatible", "叠加来源的坐标和单位不可比，请分别查看", status_code=422
                )
            if record["kind"] in {"raw", "sample"}:
                source = (record.get("frame_detail") or {}).get("ccd", {}).get("points") or record["ccd"]["points"]
                if capture_turn_index is not None:
                    source = self._capture_interval(record, capture_turn_index, exposure_start, exposure_end)
                label = record.get("sample_name") or (
                    record.get("band_name") if record.get("sample_no") != 0 else None
                ) or item_id
                if is_active:
                    physical_ccd = int(record['ccd']['index'])
            else:
                if visible_x_axis == 'point_index':
                    raise SpectrumViewerError('spectrum_raw_required', '按 CCD 点位打印需要原始谱图', status_code=422)
                source = record["line"]["points"]
                label = record["line"].get("element") or (record.get("sample_names") or [item_id])[0]
            points: list[tuple[float, float]] = []
            point_indices = []
            for point_index, point in enumerate(source):
                x = point.get("wavelength_nm")
                if x is None:
                    x = point.get("step", point.get("x", point_index))
                index_on_ccd = int(point.get('point_index', point_index))
                x = (float(index_on_ccd) if visible_x_axis == 'point_index' else
                     float(x) + (reference_shift if record['kind'] in {'raw', 'sample'} else 0.0))
                if mode == "peak":
                    y = point.get("peak")
                elif mode == "back":
                    y = point.get("back")
                else:
                    y = point.get("value", point.get("peak", point.get("adc")))
                if y is not None and math.isfinite(x) and math.isfinite(float(y)):
                    points.append((x, float(y)))
                    point_indices.append(index_on_ccd)
            curves.append(
                {
                    "coordinate_system": coordinates,
                    "id": item_id,
                    "label": str(label),
                    "points": points,
                    "color": _SPECTRUM_PDF_COLORS[index % len(_SPECTRUM_PDF_COLORS)],
                    "priority": (priority_record_id or record_id) == item_id,
                    "point_indices": point_indices,
                    # FmPrintCcd.PrintBlack scales against the whole CCD, with DefaultMaxAvg=5000.
                    "grayscale_max": max(5000.0, max((value for _, value in points), default=0.0)),
                    "point_width_um": record.get('layout', {}).get('point_width_um', record.get('layout', {}).get('point_width')),
                    "raw": record['kind'] in {'raw', 'sample'},
                }
            )
        label = mode
        if mode == 'mean' and exposure_start is not None:
            units = '旧版积分强度' if intensity_mode == 'legacy_2_0_2' or capture_turn_index is not None else 'ADC'
            label = f'曝光 {exposure_start}–{exposure_end} 帧 · {units}'
        return self.render_curves_pdf(curves, record_id, label, physical_ccd, line, reference_shift,
            visible_x_min, visible_x_max, visible_y_min, visible_y_max, visible_x_axis=visible_x_axis,
            print_scope=print_scope, print_layers=print_layers, print_scale=print_scale, paper=paper)

    @staticmethod
    def render_curves_pdf(curves, record_id, mode, physical_ccd, line, reference_shift,
                          visible_x_min, visible_x_max, visible_y_min, visible_y_max, *,
                          visible_x_axis, print_scope, print_layers, print_scale, paper):
        layers = list(dict.fromkeys(print_layers if print_layers is not None else ['curve']))
        if not layers or set(layers) - {'curve', 'grayscale'}:
            raise SpectrumViewerError('spectrum_print_layers_invalid', '灰度谱带和峰形至少选择一项', status_code=422)
        if print_scope not in {'visible', 'ccd'} or print_scale not in {'fit_long', 'fit_short', 'ccd_10x'} or paper not in {'A4', 'A3', 'Letter'}:
            raise SpectrumViewerError('spectrum_print_options_invalid', '打印范围、比例或纸型无效', status_code=422)
        if ('grayscale' in layers or print_scale == 'ccd_10x' or print_scope == 'ccd') and any(not curve['raw'] for curve in curves):
            raise SpectrumViewerError('spectrum_raw_required', 'CCD 灰度和物理比例输出需要原始谱图', status_code=422)
        if print_scope == 'ccd':
            all_points = [point for curve in curves for point in curve['points']]
            if not all_points:
                raise SpectrumViewerError('spectrum_print_empty', '当前 CCD 没有可打印点', status_code=422)
            visible_x_min, visible_x_max = min(p[0] for p in all_points), max(p[0] for p in all_points)
            visible_y_min, visible_y_max = min(0, min(p[1] for p in all_points)), max(1, max(p[1] for p in all_points))
        physical_width_mm = None
        if print_scale == 'ccd_10x':
            widths = [float(curve.get('point_width_um') or 0) for curve in curves]
            if any(not math.isfinite(width) or width <= 0 for width in widths) or max(widths) - min(widths) > 1e-6:
                raise SpectrumViewerError('spectrum_point_width_unavailable', '未记录一致的 CCD 点宽，无法按十倍物理比例打印', status_code=422)
            for curve in curves:
                curve['points'] = [(index, value) for index, (x, value) in zip(curve['point_indices'], curve['points'], strict=True)
                                   if visible_x_min <= x <= visible_x_max]
            selected = [point for curve in curves for point in curve['points']]
            if not selected:
                raise SpectrumViewerError('spectrum_print_empty', '当前图像没有可打印点', status_code=422)
            visible_x_min, visible_x_max = min(p[0] for p in selected), max(p[0] for p in selected)
            # Old CalGraphicWidth counts inclusive CCD pixels, including both endpoints.
            physical_width_mm = (visible_x_max - visible_x_min + 1) * widths[0] * 10 / 1000
        if visible_x_axis == 'point_index' and not any(visible_x_min <= x <= visible_x_max for curve in curves for x, _ in curve['points']):
            raise SpectrumViewerError('spectrum_print_empty', '当前图像没有可打印点', status_code=422)
        try:
            content, metadata = render_spectrum_pdf(curves, record_id, mode, physical_ccd, line, reference_shift,
                visible_x_min, visible_x_max, visible_y_min, visible_y_max,
                layers=layers, print_scale=print_scale, paper=paper, physical_width_mm=physical_width_mm)
        except ValueError as exc:
            raise SpectrumViewerError('spectrum_print_physical_size_exceeds_page', str(exc), status_code=422) from exc
        return content, {**metadata, 'print_scope': print_scope, 'print_layers': layers,
                         'print_scale': print_scale, 'paper': paper, 'physical_width_mm': physical_width_mm}
