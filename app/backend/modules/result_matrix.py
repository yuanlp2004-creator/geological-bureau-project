"""Decode one stored DAT/PDT line in sample/repeat order, without rescaling."""

import hashlib
import json
import math
import struct
from typing import Any

DAT_HEAD = 0x0A64
PDT_HEAD = 0x0A70
EXP_SEG_PDT_HEAD = 0x0A73


class ResultMatrixError(ValueError):
    def __init__(self, code: str, message: str, **details: int):
        super().__init__(message)
        self.code = code
        self.details = details


_KINDS = {"dat": "value", "pdt": "peak_back"}


def matrix_metadata(row) -> dict[str, Any]:
    """Older rows omitted redundant format fields. Never override an explicit contradiction."""
    try:
        payload = json.loads(row["payload_json"])
    except (TypeError, ValueError) as exc:
        raise ResultMatrixError("result_matrix_shape_invalid", "结果矩阵的元数据无法读取") from exc
    if not isinstance(payload, dict) or row["format"] not in _KINDS:
        raise ResultMatrixError("result_matrix_shape_invalid", "结果矩阵的元数据或文件类型无效")
    payload.setdefault("format", row["format"])
    payload.setdefault("matrix_kind", _KINDS[row["format"]])
    return payload


def _valid_line(line: Any, index: int) -> bool:
    if not isinstance(line, dict):
        return False
    wave = line.get("wavelength_nm")
    position = line.get("index", index)
    back, digits = line.get("back"), line.get("digits", 0)
    # The legacy wavelength field is an IEEE single, including when a JSON
    # writer happened to encode an integral value without a decimal point.
    return (isinstance(line.get("element", ""), str)
            and type(position) is int and position == index
            and type(digits) is int and -32768 <= digits <= 32767
            and (back is None or (type(back) is int and -32768 <= back <= 32767))
            and (wave is None or (type(wave) in (int, float) and abs(wave) <= 3.4028234663852886e38)))


def _valid_samples(payload: dict[str, Any], samples: list) -> bool:
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict) or not isinstance(sample.get("name", ""), str):
            return False
        expanded, group, repeat = sample.get("expanded_index", index), sample.get("sample_index", 0), sample.get("repeat_index", 1)
        if (type(expanded) is not int or expanded != index or type(group) is not int or not 0 <= group < len(samples)
                or type(repeat) is not int or not 1 <= repeat <= len(samples)):
            return False
    # Minimal historical matrices have only sample_rows. Where the original
    # grouping is present, check the expansion against every stored label.
    if "sample_reps" not in payload and "sample_names" not in payload:
        return True
    names = payload.get("sample_names")
    reps = payload.get("sample_reps")
    if not isinstance(names, list) or not isinstance(reps, list) or len(names) != len(reps):
        return False
    if (payload.get("sample_count", len(names)) != len(names)
            or not all(isinstance(name, str) for name in names)
            or not all(type(count) is int and count > 0 for count in reps) or sum(reps) != len(samples)):
        return False
    index = 0
    for group, (name, count) in enumerate(zip(names, reps)):
        for repeat in range(1, count + 1):
            sample = samples[index]
            if (sample.get("name") != name or sample.get("sample_index", group) != group
                    or sample.get("repeat_index", repeat) != repeat):
                return False
            index += 1
    return True


def _valid_segment(segment: Any) -> bool:
    return (isinstance(segment, dict)
            and all(type(segment.get(key)) is int for key in ("left", "right"))
            and 0 <= segment["left"] <= segment["right"] <= 255)


def validate_matrix_layout(row, payload: dict[str, Any], *, fmt: str, line: int | None = None) -> None:
    """Validate the full shape before interpreting a line or matching a method."""
    if not isinstance(payload, dict):
        raise ResultMatrixError("result_matrix_shape_invalid", "结果矩阵的元数据无效")
    line_count, band_count = payload.get("line_count"), payload.get("band_count")
    if not (type(line_count) is int and line_count > 0 and type(band_count) is int and band_count > 0):
        raise ResultMatrixError("result_matrix_shape_invalid", "结果矩阵行列数无效")
    if line is not None and not 0 <= line < line_count:
        raise ResultMatrixError(
            "spectrum_line_invalid", "Line selection is outside the result matrix", line_count=line_count
        )
    matrix = row["matrix_blob"]
    kind = _KINDS.get(fmt)
    segments = payload.get("exposure_segments", [])
    lines, samples = payload.get("lines"), payload.get("sample_rows")
    if (not kind or payload.get("format", fmt) != fmt or payload.get("matrix_kind", kind) != kind
            or not isinstance(matrix, bytes) or len(matrix) != line_count * band_count * (8 if fmt == "pdt" else 4)
            or not isinstance(lines, list) or len(lines) != line_count
            or not isinstance(samples, list) or len(samples) != band_count
            or not all(_valid_line(entry, index) for index, entry in enumerate(lines))
            or not _valid_samples(payload, samples)
            or not isinstance(segments, list)
            or (segments and (fmt != "pdt" or len(segments) != line_count or not all(map(_valid_segment, segments))))):
        raise ResultMatrixError("result_matrix_shape_invalid", "结果矩阵与记录的格式、谱线或样品数不符")


def verified_matrix(row, payload: dict[str, Any], *, fmt: str, line: int | None = None) -> bytes:
    """Check the entire matrix once, before decoding any subset of its cells."""
    validate_matrix_layout(row, payload, fmt=fmt, line=line)
    header = payload.get("header")
    if header is not None and (
        (fmt == "dat" and header != DAT_HEAD) or
        (fmt == "pdt" and header != (EXP_SEG_PDT_HEAD if payload.get("exposure_segments") else PDT_HEAD))
    ):
        raise ResultMatrixError("result_matrix_shape_invalid", "结果文件头与矩阵类型或分段曝光信息不符")
    matrix = row["matrix_blob"]
    digest = hashlib.sha256(matrix).hexdigest()
    if digest != row["matrix_sha256"] or payload.get("matrix_sha256", digest) != digest:
        raise ResultMatrixError("result_matrix_integrity_failed", "结果矩阵 SHA-256 校验失败")
    if not all(math.isfinite(value) for (value,) in struct.iter_unpack("<f", matrix)):
        raise ResultMatrixError("result_matrix_nonfinite", "结果矩阵包含无效数值")
    return matrix


def decode_result_line(payload: dict[str, Any], matrix: bytes, *, line: int) -> dict[str, Any]:
    """Decode one line from verified_matrix, in the original row order."""
    band_count = payload["band_count"]
    peak_back = payload["matrix_kind"] == "peak_back"
    cell = struct.Struct("<ff" if peak_back else "<f")

    sample_rows = payload["sample_rows"]
    points = []
    for index in range(band_count):
        values = cell.unpack_from(matrix, (line * band_count + index) * cell.size)
        sample = sample_rows[index]
        measurement = {"peak": values[0], "back": values[1]} if peak_back else {"value": values[0]}
        points.append({
            "point_index": index,
            "x": index,
            "sample_index": sample.get("sample_index"),
            "repeat_index": sample.get("repeat_index"),
            "sample_name": sample.get("name"),
            **measurement,
        })
    metadata = payload["lines"][line]
    return {**metadata, "index": line, "points": points}
