"""后处理源数据查询与结果记录装配。"""

from __future__ import annotations

import json
import sqlite3
import struct
from typing import Any
from ..acquisition import SampleQueries
from ..analysis import method_curve_options
from ..legacy_migration import LegacyMigrationService
from ..methods import MethodService
from ..spectrum_migration import SpectrumSources
from ...db import Database
from ..result_migration import ResultSources
from .errors import PostProcessingError
from .pdt import pdt_candidates
from .serialization import _sha


def _unpack_uint16(blob: bytes, count: int) -> list[int]:
    if len(blob) != count * 2:
        raise PostProcessingError(
            "postprocessing_blob_invalid",
            "原始 CCD 帧长度与布局不一致",
            status_code=500,
            details={"expected": count * 2, "actual": len(blob)},
        )
    return list(struct.unpack(f"<{count}H", blob))


def _pack_float32(values: list[float]) -> bytes:
    return struct.pack(f"<{len(values)}f", *values)


class PostProcessingRepository:
    def __init__(self, database: Database, *, methods: MethodService):
        self.database = database
        self.methods = methods

    @staticmethod
    def _id(kind: str, value: int | str) -> str:
        return f"{kind}:{value}"

    @staticmethod
    def _split(identifier: str) -> tuple[str, str]:
        try:
            kind, value = str(identifier).split(":", 1)
        except ValueError:
            raise PostProcessingError(
                "postprocessing_record_invalid", "记录 ID 必须为 raw:<id>、sample:<id> 或 result:<id>"
            ) from None
        if kind not in {"raw", "sample", "result", "recalc"} or not value:
            raise PostProcessingError("postprocessing_record_invalid", "不支持的后处理记录 ID")
        return kind, value

    def edt_records(self, limit: int | None = 200, source_sha256: str | None = None) -> list[dict[str, Any]]:
        with self.database.read() as db:
            maximum = max(1, min(int(limit), 500)) if limit is not None else None
            if source_sha256 and (maximum is None or maximum > 200):
                db.execute('PRAGMA mmap_size = 1073741824')
            rows = SpectrumSources(db).full_time_index(source_sha256, maximum)
        return [
            {
                "id": self._id("raw", int(row["id"])),
                "kind": "raw",
                "format": row["format"],
                "source_sha256": row["source_sha256"],
                "record_index": int(row["record_index"]),
                "sample_no": row["sample_no"],
                "sample_name": row["sample_name"],
                "band_name": row["band_name"] or row["long_name"],
                "measure_time": row["measure_time"],
                "frame_count": int(row["frame_count"]),
                "ccd_count": int(row["ccd_count"]),
                "points_per_ccd": int(row["points_per_ccd"]),
                "ccd_indices": json.loads(row["ccd_indices_json"] or "[]"),
                "layout": json.loads(row["layout_json"] or "{}"),
                "ignition": json.loads(row["ignition_json"] or "{}"),
                "details": json.loads(row["details_json"] or "{}"),
            }
            for row in rows
        ]

    def _raw(self, identifier: str, db: sqlite3.Connection | None = None) -> sqlite3.Row:
        kind, value = self._split(identifier)
        if kind != "raw" or not value.isdigit():
            raise PostProcessingError("postprocessing_raw_required", "此操作只接受 raw:<id> 记录")
        if db is None:
            with self.database.read() as connection:
                return self._raw(identifier, connection)
        row = SpectrumSources(db).full_time(int(value))
        if row is None:
            raise PostProcessingError(
                "postprocessing_full_interval_not_found",
                "未找到已提交的 EDT/CMT 全时记录",
                status_code=404,
                details={"record_id": identifier},
            )
        return row

    @staticmethod
    def _raw_frames(row: sqlite3.Row, phase: str = "burn") -> tuple[list[list[list[int]]], int, int, int]:
        ignition = json.loads(row["ignition_json"] or "{}")
        count = int(ignition.get(f"{phase}_count") or 0)
        ccd_count = int(row["ccd_count"])
        points = int(row["points_per_ccd"])
        blob = bytes((row["burn_adcs_blob"] if phase == "burn" else row["dark_adcs_blob"]) or b"")
        expected = count * ccd_count * points * 2
        if count <= 0 or len(blob) != expected:
            raise PostProcessingError(
                "postprocessing_frame_unavailable",
                "源记录没有完整的原始帧",
                status_code=409,
                details={"phase": phase, "expected": expected, "actual": len(blob)},
            )
        digest = row[f"{phase}_sha256"]
        if digest and _sha(blob) != digest:
            raise PostProcessingError("postprocessing_frame_integrity", "原始积分哈希不符，不能读取该区间",
                                      status_code=409, details={"phase": phase})
        frames: list[list[list[int]]] = []
        stride = ccd_count * points
        for frame_index in range(count):
            frames.append(
                [
                    _unpack_uint16(
                        blob[
                            (frame_index * stride + ccd * points) * 2 : (frame_index * stride + (ccd + 1) * points) * 2
                        ],
                        points,
                    )
                    for ccd in range(ccd_count)
                ]
            )
        return frames, count, ccd_count, points

    def interval(
        self, record_id: str, *, ccd: int = 0, start_frame: int = 1, end_frame: int | None = None, phase: str = "burn"
    ) -> dict[str, Any]:
        with self.database.read() as db:
            row = self._raw(record_id, db)
            frames, count, ccd_count, points = self._raw_frames(row, phase)
        if not 0 <= ccd < ccd_count:
            raise PostProcessingError(
                "postprocessing_ccd_invalid", "CCD 选择超出源布局", details={"ccd_count": ccd_count}
            )
        end = count if end_frame is None else int(end_frame)
        start = int(start_frame)
        if not 1 <= start <= end <= count:
            raise PostProcessingError(
                "postprocessing_interval_invalid",
                "曝光区间超出源帧范围",
                details={"frame_count": count, "start": start, "end": end},
            )
        selected = [frames[index][ccd] for index in range(start - 1, end)]
        mean = [sum(frame[index] for frame in selected) / len(selected) for index in range(points)]
        return {
            "id": record_id,
            "source_sha256": row["source_sha256"],
            "measure_time": row["measure_time"],
            "format": row["format"],
            "ccd": ccd,
            "phase": phase,
            "start_frame": start,
            "end_frame": end,
            "frame_count": len(selected),
            "points_per_ccd": points,
            "frames": [
                {"frame_index": index, "adc": values, "sha256": _sha(struct.pack(f"<{len(values)}H", *values))}
                for index, values in enumerate(selected, start=start)
            ],
            "mean": {"values": mean, "sha256": _sha(_pack_float32(mean))},
        }

    @staticmethod
    def _conversion_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "status": row["status"],
            "input_sha256": row["input_sha256"],
            "source_record_ids": json.loads(row["source_record_ids_json"]),
            "source_hashes": json.loads(row["source_hashes_json"]),
            "sample_ids": json.loads(row["sample_ids_json"]),
            "task_ids": json.loads(row["task_ids_json"]),
            "report": json.loads(row["report_json"]),
        }

    def conversions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.database.read() as db:
            return [
                self._conversion_dict(row)
                for row in db.execute(
                    "SELECT * FROM postprocessing_conversion_runs ORDER BY created_at DESC LIMIT ?",
                    (max(1, min(int(limit), 200)),),
                ).fetchall()
            ]

    def recalculation_options(self, limit: int, curves: list[dict[str, Any]], *, page: str = 'all',
                              before_result: int | None = None, before_sample: int | None = None,
                              focus_result: int | None = None,
                              focus: tuple[list[int], list[dict[str, Any]]] | None = None) -> dict[str, Any]:
        maximum = max(1, min(int(limit), 500))
        cursors = {}
        if len(curves) > maximum:
            curves = curves[:maximum]
            cursors['next_curve'] = curves[-1]['id']
        with self.database.read() as db:
            reader = self.methods.bind_snapshots(db)
            published = reader.published()
            methods = [
                {
                    "method_version_id": item.version_id,
                    "method_id": item.method.id,
                    "version": item.version,
                    "name": item.method.name,
                    "legacy_modified_at": (item.payload.get("legacy_migration") or {}).get("modified_at"),
                }
                for item in published
            ]
            sources: list[dict[str, Any]] = []
            imports = {}
            results = ResultSources(db)
            pdt_rows = results.pdt_page(maximum + 1, before_result) if page in {'all', 'results'} else []
            if len(pdt_rows) > maximum:
                pdt_rows = pdt_rows[:maximum]
                cursors['next_result'] = pdt_rows[-1]['id']
            if focus_result is not None and all(row['id'] != focus_result for row in pdt_rows):
                opened = results.pdt_header(focus_result)
                if opened is None:
                    raise PostProcessingError('postprocessing_result_not_found', '打开的 PDT 已不可用，请刷新后重试', status_code=404)
                pdt_rows.insert(0, opened)
            for row in pdt_rows:
                payload = json.loads(row["payload_json"] or "{}")
                legacy_id = payload.get("method_legacy_id")
                if legacy_id is not None and legacy_id not in imports:
                    imports[legacy_id] = LegacyMigrationService.method_candidates(db, legacy_id)
                imported = imports.get(legacy_id, ())
                sources.append(
                    {
                        "id": self._id("result", row["id"]),
                        "kind": "result",
                        'format':row['format'],
                        "label": f"{str(row['format']).upper()} 结果 #{row['id']}",
                        "source_sha256": row["source_sha256"],
                        "method_id": None if len(imported) > 1 else payload.get("method_target_id"),
                        "method_match_status": "ambiguous" if len(imported) > 1 else payload.get("method_match_status"),
                        **pdt_candidates(payload, published, imported),
                        "measure_time": payload.get("measure_time"),
                    }
                )
            samples = SampleQueries(db).recalculable(maximum + 1, before_id=before_sample) if page in {'all', 'samples'} else []
            if len(samples) > maximum:
                samples = samples[:maximum]
                cursors['next_sample'] = samples[-1]['id']
            if focus is not None:
                sample_ids, active_curves = focus
                queries = SampleQueries(db)
                selected = [queries.recalculable_sample(i) for i in sample_ids]
                if None in selected:
                    raise PostProcessingError("postprocessing_file_sample", "原分析批次含不可重算的样品，请核对数据来源")
                pinned = set(sample_ids)
                samples = [*selected, *(row for row in samples if row["id"] not in pinned)]
                active_ids = {curve["id"] for curve in active_curves}
                curves = [*active_curves, *(item for item in curves if item["id"] not in active_ids)]
            for row in samples:
                sources.append(
                    {
                        "id": self._id("sample", row["id"]),
                        "kind": "sample",
                        "label": row["sample_name"] or "",
                        "original_name": row["sample_name_original"],
                        "task_id": row["task_id"],
                        "repeat_index": row["repeat_index"],
                        "source_sha256": row["result_sha256"],
                        "method_version_id": row["method_version_id"],
                        "measure_time": row["measure_time"],
                    }
                )
            linked = {vid for source in sources for vid in source.get("pdt_versions", [])}
            versions = {item.version_id: item for item in published}
            curves = [*curves, *(option for item in published if item.version_id in linked
                                 for option in method_curve_options(item))]
            lines = {version_id: {str(line["id"]): line for line in (version.payload.get("lines") or []) if "id" in line}
                     for version_id, version in versions.items()}
            curves = [
                {
                    **item,
                    "method_name": versions[item["method_version_id"]].method.name,
                    "method_version": versions[item["method_version_id"]].version,
                    **{key: value for key, value in lines[item["method_version_id"]].get(item["line_id"], {}).items()
                       if key in {"element", "wavelength_nm"}},
                }
                for item in curves
                if item["method_version_id"] in versions
            ]
        return {"methods": methods, "sources": sources, "curve_snapshots": curves, **cursors}

    @staticmethod
    def _recalc_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "status": row["status"],
            "input_sha256": row["input_sha256"],
            "result": json.loads(row["result_json"]),
            "report": json.loads(row["report_json"]),
            "result_sha256": row["result_sha256"],
        }

    def recalculations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.database.read() as db:
            return [
                self._recalc_dict(row)
                for row in db.execute(
                    "SELECT * FROM postprocessing_recalculation_runs ORDER BY created_at DESC LIMIT ?",
                    (max(1, min(int(limit), 200)),),
                ).fetchall()
            ]

    @staticmethod
    def _export_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "status": row["status"],
            "input_sha256": row["input_sha256"],
            "path": row["actual_path"],
            "content_sha256": row["content_sha256"],
            "byte_length": int(row["byte_length"]),
            "report": json.loads(row["report_json"]),
        }

    def exports(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.database.read() as db:
            return [
                self._export_dict(row)
                for row in db.execute(
                    "SELECT * FROM postprocessing_exports ORDER BY created_at DESC LIMIT ?",
                    (max(1, min(int(limit), 200)),),
                ).fetchall()
            ]
