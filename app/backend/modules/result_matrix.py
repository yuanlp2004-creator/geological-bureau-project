"""Decode one stored DAT/PDT line in sample/repeat order, without rescaling."""

import struct
from typing import Any


class ResultMatrixError(ValueError):
    def __init__(self, code: str, message: str, **details: int):
        super().__init__(message)
        self.code = code
        self.details = details


def decode_result_line(payload: dict[str, Any], matrix: bytes, *, line: int) -> dict[str, Any]:
    line_count = int(payload.get("line_count") or 0)
    band_count = int(payload.get("band_count") or 0)
    if not 0 <= line < line_count:
        raise ResultMatrixError(
            "spectrum_line_invalid", "Line selection is outside the result matrix", line_count=line_count
        )
    peak_back = payload.get("matrix_kind") == "peak_back"
    cell = struct.Struct("<ff" if peak_back else "<f")
    if len(matrix) != line_count * band_count * cell.size:
        raise ResultMatrixError("result_matrix_shape_invalid", "Stored result matrix does not match its metadata")

    sample_rows = payload.get("sample_rows") or []
    points = []
    for index in range(band_count):
        values = cell.unpack_from(matrix, (line * band_count + index) * cell.size)
        sample = sample_rows[index] if index < len(sample_rows) else {}
        measurement = {"peak": values[0], "back": values[1]} if peak_back else {"value": values[0]}
        points.append({
            "point_index": index,
            "x": index,
            "sample_index": sample.get("sample_index"),
            "repeat_index": sample.get("repeat_index"),
            "sample_name": sample.get("name"),
            **measurement,
        })
    lines = payload.get("lines") or []
    metadata = lines[line] if line < len(lines) else {}
    return {**metadata, "index": line, "points": points}
