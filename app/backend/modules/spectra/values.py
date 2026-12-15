"""Viewer errors, record identifiers and numeric display helpers."""

from __future__ import annotations

import json
import math
from typing import Any


class SpectrumViewerError(Exception):
    def __init__(self, code: str, message: str, *, status_code: int = 404, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


def _json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _finite(value: float | None) -> float | None:
    return float(value) if value is not None and math.isfinite(float(value)) else None


def parse_record_id(record_id: str) -> tuple[str, int]:
    try:
        kind, identifier = record_id.split(":", 1)
        identifier = int(identifier)
        if kind in {"raw", "result", "sample", "dispersion"} and identifier > 0:
            return kind, identifier
    except (ValueError, AttributeError):
        pass
    raise SpectrumViewerError(
        "spectrum_record_invalid", "record id must be raw:<id> or result:<id>", status_code=422
    )


def point_details_text(details: dict, orientation: str) -> str:
    """Clipboard export uses the same verified raw values as the detail view and PDF."""
    header = f"{details['sample_name']}\tCCD{details['ccd_index'] + 1}\t点{details['point_index'] + 1}\t{details.get('wavelength_nm') or ''}"
    if orientation == 'vertical':
        return '\n'.join([header, '阶段\t积分序号\t原始强度 ADC',
            *[f"{'燃烧' if row['phase'] == 'burn' else '空白'}\t{row['integration']}\t{row['value']}" for row in details['rows']]])
    if orientation == 'horizontal':
        return '\t'.join([header,
            *[f"{'燃烧' if row['phase'] == 'burn' else '空白'}{row['integration']}\t{row['value']}" for row in details['rows']]])
    raise SpectrumViewerError('spectrum_copy_orientation_invalid', '复制方向无效', status_code=422)
