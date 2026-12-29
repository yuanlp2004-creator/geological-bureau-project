"""Decode committed raw CCD records and result lines without database access."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import struct
from typing import Any

from ..result_matrix import ResultMatrixError, decode_result_line, matrix_metadata, verified_matrix
from ..wavelength import ccd_left_step, wavelength_or_none as _wave
from .values import SpectrumViewerError, _finite, _json


@lru_cache(maxsize=32)
def _wavelengths(left_step, count, offset, coefficients):
    # Only geometry is shared. Never cache measured values or integrity checks.
    return tuple(_wave(left_step + index + offset, coefficients) for index in range(count))


def decode_raw(
    row: Any,
    *,
    ccd: int,
    detail: str,
    phase: str,
    frame: int,
    exposure_start: int | None,
    exposure_end: int | None,
    intensity_mode: str = "stored",
    working_layout: dict | None = None,
    verify_source: bool = False,
    reference_offset_points: int = 0,
) -> dict[str, Any]:
    stored_layout = _json(row["layout_json"], {})
    if stored_layout.get('endianness', 'little') != 'little':
        raise SpectrumViewerError("spectrum_frame_endianness_invalid", "谱图字节序不受支持", status_code=409)
    layout = working_layout or stored_layout
    ignition = _json(row["ignition_json"], {})
    indices = [int(item) for item in layout.get("ccd_indices", [])]
    points_per_ccd = int(row["points_per_ccd"])
    ccd_count = int(row["ccd_count"])
    if not 0 <= ccd < ccd_count:
        raise SpectrumViewerError(
            "spectrum_ccd_invalid",
            "CCD selection is outside the installed CCD range",
            status_code=422,
            details={"ccd_count": ccd_count},
        )
    gaps = [float(item) for item in layout.get("gap_points", [])]
    coefficients = [float(item) for item in layout.get("ws_cof", [])]
    physical_index = indices[ccd] if ccd < len(indices) else ccd
    left_step = ccd_left_step(physical_index, points_per_ccd, gaps)
    mean_blob = bytes(row["mean_blob"] or b"")
    expected_mean = ccd_count * points_per_ccd
    if mean_blob and len(mean_blob) != expected_mean * 4:
        raise SpectrumViewerError(
            "spectrum_mean_shape_invalid", "Stored mean data does not match its CCD layout", status_code=500
        )
    legacy_mean = intensity_mode == 'legacy_2_0_2' and detail != 'frame' and row['burn_adcs_blob']
    if verify_source and mean_blob and not legacy_mean and exposure_start is None and (
        row['mean_sha256'] and hashlib.sha256(mean_blob).hexdigest() != row['mean_sha256']
    ):
        raise SpectrumViewerError("spectrum_mean_integrity_failed", "平均强度 SHA-256 校验失败", status_code=409)

    def points(values: list[float] | tuple[float, ...], *, include_adc: bool = False) -> list[dict[str, Any]]:
        result = []
        waves = _wavelengths(left_step, len(values), reference_offset_points, tuple(coefficients))
        for point_index, value in enumerate(values):
            step = left_step + point_index
            item: dict[str, Any] = {
                "point_index": point_index,
                "step": step,
                "wavelength_nm": waves[point_index],
                "value": float(value),
            }
            if include_adc:
                item["adc"] = int(value)
            result.append(item)
        return result

    selected = struct.unpack_from(f"<{points_per_ccd}f", mean_blob, ccd * points_per_ccd * 4) if mean_blob and not legacy_mean else []
    bad_frames = _json(row["bad_frame_indices_json"], [])

    def verify_phase(chosen_phase, blob, start, stop):
        if not verify_source:
            return
        digest = row[f'{chosen_phase}_sha256']
        if (digest and hashlib.sha256(blob).hexdigest() != digest) or any(
            item.get('phase') == chosen_phase and start <= int(item['index']) < stop for item in bad_frames
        ):
            raise SpectrumViewerError('spectrum_frame_integrity_failed', '原始帧损坏或 SHA-256 校验失败', status_code=409)

    exposure_segment = None
    if exposure_start is not None or exposure_end is not None:
        if exposure_start is None or exposure_end is None:
            raise SpectrumViewerError(
                "spectrum_exposure_invalid",
                "exposure_start and exposure_end must be provided together",
                status_code=422,
            )
        burn_count = int(ignition.get("burn_count") or 0)
        if not 1 <= exposure_start <= exposure_end <= burn_count:
            raise SpectrumViewerError(
                "spectrum_exposure_invalid",
                "Exposure interval is outside the stored burn frames",
                status_code=422,
                details={"burn_count": burn_count},
            )
        if not legacy_mean:
            burn_blob = bytes(row["burn_adcs_blob"] or b"")
            if len(burn_blob) != burn_count * expected_mean * 2:
                raise SpectrumViewerError(
                    "spectrum_frame_shape_invalid", "Stored raw frames do not match their layout", status_code=500
                )
            verify_phase('burn', burn_blob, exposure_start - 1, exposure_end)
            totals = [0] * points_per_ccd
            for index in range(exposure_start - 1, exposure_end):
                offset = (index * expected_mean + ccd * points_per_ccd) * 2
                for point, value in enumerate(struct.unpack_from(f"<{points_per_ccd}H", burn_blob, offset)):
                    totals[point] += value
            divisor = exposure_end - exposure_start + 1
            selected = [total / divisor for total in totals]
            exposure_segment = {"start": exposure_start, "end": exposure_end, "count": divisor}
    if legacy_mean:
        from ..spectrum_observation import legacy_observation_points, LegacyObservationError
        try:
            selected, exposure_segment = legacy_observation_points(row, ccd, exposure_start, exposure_end)
        except LegacyObservationError as exc:
            raise SpectrumViewerError('spectrum_legacy_view_invalid', str(exc), status_code=422) from exc
    details = _json(row["details_json"], {})
    result: dict[str, Any] = {
        "id": f"raw:{int(row['id'])}",
        "kind": "raw",
        "intensity_mode": intensity_mode,
        "reference_offset_points": reference_offset_points,
        "format": row["format"],
        "source_sha256": row["source_sha256"],
        "record_index": int(row["record_index"]),
        "band_id": row["band_id"],
        "sample_name": row["sample_name"],
        "sample_no": row["sample_no"],
        "band_name": row["band_name"] or row["long_name"],
        "measure_time": row["measure_time"],
        "reference_step": row["real_ref_step"],
        "angle_deg": _finite(details.get("angle_deg")),
        "exposure_segment": exposure_segment,
        "layout": {**layout, "ccd_indices": indices, "ccd_count": ccd_count, "points_per_ccd": points_per_ccd},
        "ignition": ignition,
        "bad_frame_indices": bad_frames,
        "ccd": {"position": ccd, "index": physical_index, "points": points(selected)},
        "frame_detail": None,
    }
    if detail == "frame":
        if phase not in {"burn", "dark"}:
            raise SpectrumViewerError("spectrum_phase_invalid", "phase must be burn or dark", status_code=422)
        blob = bytes((row["burn_adcs_blob"] if phase == "burn" else row["dark_adcs_blob"]) or b"")
        count = int(ignition.get(f"{phase}_count") or 0)
        expected = count * expected_mean * 2
        if count <= 0 or not blob:
            raise SpectrumViewerError(
                "spectrum_frame_unavailable", "The requested raw frame is not stored", status_code=404
            )
        if len(blob) != expected:
            raise SpectrumViewerError(
                "spectrum_frame_shape_invalid", "Stored raw frames do not match their layout", status_code=500
            )
        if not 0 <= frame < count:
            raise SpectrumViewerError(
                "spectrum_frame_invalid",
                "Frame selection is outside the available range",
                status_code=422,
                details={"frame_count": count},
            )
        offset = (frame * expected_mean + ccd * points_per_ccd) * 2
        if exposure_segment is None or phase != 'burn':
            verify_phase(phase, blob, frame, frame + 1)
        elif verify_source and any(item.get('phase') == phase and int(item['index']) == frame for item in bad_frames):
            raise SpectrumViewerError('spectrum_frame_integrity_failed', '所选原始帧已标记损坏', status_code=409)
        values = struct.unpack_from(f"<{points_per_ccd}H", blob, offset)
        result["frame_detail"] = {
            "phase": phase,
            "index": frame,
            "frame_count": count,
            "ccd": {"position": ccd, "index": physical_index, "points": points(list(values), include_adc=True)},
        }
    return result


def decode_result_matrix(row: Any, *, line: int) -> dict[str, Any]:
    try:
        payload = matrix_metadata(row)
        matrix = verified_matrix(row, payload, fmt=row["format"], line=line)
        decoded_line = decode_result_line(payload, matrix, line=line)
    except ResultMatrixError as exc:
        status = 422 if exc.code == "spectrum_line_invalid" else 500
        raise SpectrumViewerError(exc.code, str(exc), status_code=status, details=exc.details) from exc
    return {
        "id": f"result:{int(row['id'])}",
        "kind": "result",
        "format": row["format"],
        "source_sha256": row["source_sha256"],
        "record_index": int(row["record_index"]),
        "measure_time": payload.get("measure_time"),
        "sample_names": payload.get("sample_names") or [],
        "sample_reps": payload.get("sample_reps") or [],
        "sample_rows": payload.get("sample_rows") or [],
        "line_count": int(payload["line_count"]),
        "band_count": int(payload.get("band_count") or 0),
        "matrix_kind": payload.get("matrix_kind"),
        "matrix_order": payload.get("matrix_order"),
        "exposure_segments": payload.get("exposure_segments") or [],
        "line": decoded_line,
    }
