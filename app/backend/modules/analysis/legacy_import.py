"""Validate legacy headers as a batch, then stream repeats into a single import transaction."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from ...db import utc_now
from ..acquisition import AcquisitionService
from ..acquisition_import import AcquisitionRecordImporter
from ..calculation_profile import calculation_profile
from ..devices import DeviceService
from ..legacy_migration import LegacyMigrationError
from ..spectral_lines import exposure_interval
from ..spectrum_migration import SpectrumMigrationService, SpectrumSources
from .errors import AnalysisError
from .inputs import AnalysisInputs
from .repository import AnalysisRepository
from .rules import _operational_lines


def _repeat_groups(rows: list[dict], geometry, lines: list[dict], conditions: dict, drift: int) -> list[list[dict]]:
    intervals = [interval for line in lines if (interval := exposure_interval(line, conditions)) is not None]
    needed_frames = max([int(conditions.get('frame_count') or 0), *(end for _, end in intervals)])
    groups = []
    for row in rows:
        if (row["format"] not in ("cdt", "cmt") or not (row["sample_name"] or "").strip()
                or row["sample_no"] is None or row["sample_no"] <= 0):
            raise AnalysisError(
                "analysis_legacy_source_invalid", "仅支持已有正样号的 CDT/CMT 样品，空样和未命名记录需先核对"
            )
        AnalysisInputs.check_legacy_layout(geometry, json.loads(row["layout_json"]), lines, drift)
        if row['format'] == 'cdt' and intervals:
            raise AnalysisError('analysis_legacy_interval_required', '当前方法需要分时曝光，请打开保留完整帧的 CMT 样品')
        if row['format'] == 'cmt':
            available_frames = int(json.loads(row['ignition_json']).get('burn_count') or 0)
            if available_frames < needed_frames:
                raise AnalysisError('analysis_legacy_frame_count',
                    f'CMT 只有 {available_frames} 次采样，方法需要 {needed_frames} 次',
                    details={'required': needed_frames, 'available': available_frames})
        if (
            groups
            and groups[-1][-1]["source_sha256"] == row["source_sha256"]
            and groups[-1][-1]["sample_no"] == row["sample_no"]
            and ("sample_no_original" in groups[-1][-1]) == ("sample_no_original" in row)
        ):
            if (
                groups[-1][-1]["sample_name"] != row["sample_name"]
                or row["record_index"] != groups[-1][-1]["record_index"] + 1
            ):
                raise AnalysisError(
                    "analysis_legacy_repeat_ambiguous", "同一样号的名称或重复记录不连续，请选择完整重复组"
                )
            groups[-1].append(row)
        else:
            groups.append([row])
    if any(len(group) > 10 for group in groups):
        raise AnalysisError("analysis_legacy_repeats_limit", "旧重复组超过当前支持的十次，不能截断")
    return groups


def _analysis_name(original_name: str, standards: set[str], profile: str | None) -> str:
    if profile != "legacy_specdirect_202":
        return original_name
    # IndexOfStdNames numbers from zero. Imported method standards start at S1.
    index = re.fullmatch(r"[Ss]([0-9]+)", original_name)
    if index:
        mapped = f"S{int(index.group(1)) + 1}"
        if mapped.casefold() not in standards:
            raise ValueError("legacy standard index has no corresponding method point")
        return mapped
    if original_name[:1].casefold() == "s":
        raise ValueError("legacy standard name needs an explicit index mapping")
    return original_name


def import_legacy_sources(
    db: sqlite3.Connection, repository: AnalysisRepository, record_ids: list[int],
    method_version_id: int, actor_user_id: int | None,
) -> dict[str, Any]:
    """Preflight, payload reads, acquisition writes and audit all use the supplied connection."""
    method = repository.methods.bind_snapshots(db).by_id(method_version_id, published_only=True)
    if method is None or calculation_profile(method.payload.get("conditions", {})) != "legacy_2_0_2":
        raise AnalysisError("analysis_legacy_method_required", "旧样品须显式选择已发布的 legacy_2_0_2 方法版本")
    conditions = method.payload['conditions']
    lines = _operational_lines(method.payload)
    geometry = repository.methods.bind_geometry(db, conditions)
    drift = DeviceService.current_ccd_drift_um(db)
    rows = SpectrumSources(db).analysis_headers(record_ids)
    if len(rows) != len(record_ids):
        raise AnalysisError("spectrum_record_not_found", "旧谱记录不存在", status_code=404)
    rows.sort(key=lambda row: (row["source_sha256"], row["record_index"]))
    groups = _repeat_groups(rows, geometry, lines, conditions, drift)
    AnalysisInputs.check_legacy_line_drift(geometry, lines, drift)
    standards = {
        str(point.get("name") or "").strip().casefold()
        for line in method.payload.get("lines", [])
        for point in line.get("standard_points", [])
    }
    importer = AcquisitionRecordImporter().bind(db)
    samples = []
    name_mappings = []

    def load_record(identifier: int) -> dict:
        return SpectrumMigrationService.source_record(db, identifier)

    try:
        for group in groups:
            original_name = str(group[0]["sample_name"]).strip()
            # SpecDirect stored zero-based S indices. Names explicitly assigned
            # in the viewer already use the current method's visible numbering.
            analytical_name = original_name if "sample_no_original" in group[0] else _analysis_name(
                original_name, standards, conditions.get("storage_profile")
            )
            kind = "standard" if analytical_name.casefold() in standards else "normal"
            name_mappings.append(
                {"source_name": original_name, "analysis_name": analytical_name, "sample_kind": kind}
            )
            samples.extend(
                importer.import_legacy_group(
                    group,
                    method,
                    geometry.layout_id,
                    kind,
                    actor_user_id,
                    utc_now(),
                    analytical_name=analytical_name,
                    load_record=load_record,
                )
            )
    except LegacyMigrationError as exc:
        raise AnalysisError(exc.code, str(exc), status_code=404) from exc
    except ValueError as exc:
        raise AnalysisError(
            "analysis_legacy_data_invalid",
            "旧样品数据不足或包含损坏帧，导入已回滚",
            details={"reason": str(exc)},
        ) from exc
    visible = AcquisitionService.ordered_sample_ids(db, method_version_id, samples)
    if not visible:
        raise AnalysisError('analysis_sample_discarded', '所选样品已从可用列表移除，请选择其他样品', status_code=409)
    repository._audit(
        db,
        actor_user_id,
        "analysis.legacy.import",
        None,
        {
            "source_ids": record_ids,
            "source_hashes": [row["source_sha256"] for row in rows],
            "method_version_id": method_version_id,
            "sample_ids": samples,
            "name_mappings": name_mappings,
            "allow_ccd_drift_um": drift,
        },
    )
    return {
        "sample_ids": visible,
        "method_version_id": method_version_id,
        "calculation_profile": "legacy_2_0_2",
        "name_mappings": name_mappings,
    }
