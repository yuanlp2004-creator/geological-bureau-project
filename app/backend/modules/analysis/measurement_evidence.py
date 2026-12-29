"""Read-only projection of detector clipping for pre-marker measurements."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..acquisition import AcquisitionError, AcquisitionService
from ..methods import MethodService
from .errors import AnalysisError
from .rules import (
    ADC_LIMIT, INTERNAL_SATURATION, _operational_lines, internal_standard_diagnostic, measurement_saturated,
)


def measurement_details(db: sqlite3.Connection, run_id: int, rows=None) -> dict[int, dict[str, Any]]:
    """Use the original window and exposure. Never realign a historical measurement."""
    if rows is None:
        rows = db.execute(
            "SELECT id,sample_position,line_id,line_type,ccd_index,intermediates_json "
            "FROM analysis_line_results WHERE run_id=? AND line_type IN ('analysis','internal_standard')",
            (run_id,),
        ).fetchall()
    details = {row["id"]: json.loads(row["intermediates_json"]) for row in rows}
    samples = {}
    clipped = {}

    def saturated(row, evidence, *, interval=None, turn=None):
        if measurement_saturated(evidence):
            return True
        search = evidence.get("search") or {}
        if "saturated" in evidence or "window_start" not in search or "window_end" not in search:
            return False
        if not samples:
            samples.update(db.execute(
                "SELECT position,acquisition_sample_id FROM analysis_run_samples WHERE run_id=?", (run_id,),
            ))
        sample = samples[row["sample_position"]]
        ccd = row["ccd_index"]
        exposure = interval or evidence.get("exposure_interval", evidence.get("measurement_interval"))
        exposure = tuple(exposure) if exposure else None
        turn = evidence.get("turn_index", turn)
        key = sample, ccd, exposure, turn
        if key not in clipped:
            # Store just the affected indices, once per distinct immutable band.
            try:
                band = AcquisitionService.interval_band(db, sample, ccd, exposure, turn_index=turn)
            except AcquisitionError as exc:
                raise AnalysisError(exc.code, exc.message, details=exc.details) from exc
            clipped[key] = [i for i, value in enumerate(band["points"]) if value >= ADC_LIMIT]
        return any(search["window_start"] <= i <= search["window_end"] for i in clipped[key])

    internals = {}
    check_links = False
    for row in rows:
        evidence = details[row["id"]]
        if row["line_type"] in {"internal_standard", "analysis"} and saturated(row, evidence):
            evidence["saturated"] = True
        if row["line_type"] == "internal_standard":
            internals[row["sample_position"], row["line_id"]] = row
            check_links |= bool(evidence.get("saturated"))
        if nested := evidence.get("interval_internal_standard"):
            nested_details = nested.get("intermediates") or {}
            check_links |= "saturated" not in nested_details or measurement_saturated(nested_details)
    if not check_links:
        return details

    run = db.execute(
        "SELECT method_version_id,json_extract(input_snapshot_json,'$.legacy_line_map') FROM analysis_runs WHERE id=?",
        (run_id,),
    ).fetchone()
    version = MethodService.bind_snapshots(db).by_id(run[0])
    if version is None:
        raise AnalysisError("analysis_method_version_not_found", "分析运行引用的方法版本不存在")
    lines = _operational_lines(version.payload, legacy_line_map=run[1])
    by_id = {str(line["id"]): line for line in lines}
    for row in rows:
        line = by_id.get(row["line_id"], {})
        evidence = details[row["id"]]
        if (row["line_type"] != "analysis" or line.get("internal_standard_mode") != "line"
                or (evidence.get("invalid_internal_standard") and not evidence.get("peak_fallback"))):
            continue
        internal = internals.get((row["sample_position"], str(line.get("internal_standard_line_id"))))
        if internal is None:
            continue
        measured = details[internal["id"]]
        nested = evidence.get("interval_internal_standard") or {}
        if nested.get("interval_source") != "confirmed_result" and nested.get("intermediates"):
            # The calculation remeasured the internal line over the analysis
            # exposure. Its own standalone measurement can be clean or clipped independently.
            interval = evidence.get("exposure_interval") or evidence.get("measurement_interval")
            invalid = saturated(internal, nested["intermediates"], interval=interval,
                                turn=measured.get("turn_index"))
            if invalid:
                nested["intermediates"]["saturated"] = True
        else:
            invalid = measured.get("saturated")
        if invalid:
            evidence.pop("peak_fallback", None)
            evidence["invalid_internal_standard"] = internal_standard_diagnostic(line, lines, INTERNAL_SATURATION)
    return details
