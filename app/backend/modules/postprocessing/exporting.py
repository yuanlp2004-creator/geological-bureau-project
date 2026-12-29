"""导出行、文件编码和原子文件写入。"""

from __future__ import annotations

import csv
from contextlib import ExitStack
import io
import json
import sqlite3
import uuid
from ...file_exports import export_transaction, publish_export, xml_text as _xml_escape
from pathlib import Path
from typing import Any
from ...db import Database, utc_now
from ..result_migration import ResultSources
from .errors import PostProcessingError
from .serialization import _json, _sha
from .repository import PostProcessingRepository
from ..acquisition import AcquisitionError, AcquisitionService
from ..result_matrix import ResultMatrixError, decode_result_line, matrix_metadata, verified_matrix


class ExportService:
    def __init__(self, database: Database, repository: PostProcessingRepository):
        self.database = database
        self.repository = repository
        self.acquisition = AcquisitionService(database)

    def _rows_for_export(
        self, record_ids: list[str], kind: str, db: sqlite3.Connection
    ) -> tuple[list[str], list[list[Any]]]:
        if kind not in {"raw_intensity", "processed_intensity", "result_matrix"}:
            raise PostProcessingError("postprocessing_export_kind_invalid", "不支持的导出矩阵类型")
        if kind == "result_matrix":
            rows: list[list[Any]] = [
                [
                    "source_id",
                    "source_sha256",
                    "status",
                    "sample_name",
                    "repeat_index",
                    "line_id",
                    "element",
                    "wavelength_nm",
                    "quantitative_signal",
                    "calculated_value",
                    "curve_snapshot_id",
                    "calculation_profile",
                    "peak",
                    "back",
                    "unit",
                    "source_record_id",
                    "acquisition_task_id",
                    "acquisition_sample_id",
                    "ccd_point",
                    "position_source",
                    "range_label",
                    "range_limited",
                    "range_status",
                    "content_status",
                ]
            ]
            for identifier in record_ids:
                source_row_count = len(rows)
                kind_name, value = self.repository._split(identifier)
                if kind_name == "recalc":
                    recalc = db.execute(
                        "SELECT status, result_json FROM postprocessing_recalculation_runs WHERE id=?", (value,)
                    ).fetchone()
                    if recalc is None:
                        raise PostProcessingError("postprocessing_recalc_not_found", "重算批次不存在", status_code=404)
                    if recalc["status"] != "completed":
                        raise PostProcessingError("postprocessing_recalc_incomplete", "仅可导出已完成的重算批次")
                    payload = json.loads(recalc["result_json"])
                    for source in payload.get("sources", []):
                        for line in source.get("lines", []):
                            rows.append(
                                [
                                    identifier,
                                    source.get("source_sha256"),
                                    source.get("status") if "sample_input_sha256" in payload else "历史值·未按当前规则复核",
                                    line.get("sample_name"),
                                    line.get("repeat_index"),
                                    line.get("line_id"),
                                    line.get("element"),
                                    line.get("wavelength_nm"),
                                    line.get("quantitative_signal"),
                                    line.get("calculated_value"),
                                    line.get("curve_snapshot_id"),
                                    line.get("calculation_profile"),
                                    None,
                                    None,
                                    line.get("unit", ""),
                                    line.get("source_record_id", source.get("id")),
                                    line.get("acquisition_task_id"),
                                    line.get("acquisition_sample_id"),
                                    line.get("ccd_point"),
                                    line.get("position_source"),
                                    line.get("range_label"),
                                    line.get("range_limited"),
                                    line.get("range_status"),
                                    line.get("content_status"),
                                ]
                            )
                elif kind_name == "result":
                    row = ResultSources(db).get(int(value))
                    if row is None:
                        raise PostProcessingError("postprocessing_result_not_found", "结果矩阵不存在", status_code=404)
                    try:
                        payload = matrix_metadata(row)
                        matrix = verified_matrix(row, payload, fmt=row["format"])
                    except ResultMatrixError as exc:
                        raise PostProcessingError(exc.code, str(exc)) from exc
                    for line_index in range(payload["line_count"]):
                        line = decode_result_line(payload, matrix, line=line_index)
                        for point in line["points"]:
                            rows.append(
                                [
                                    identifier,
                                    row["source_sha256"],
                                    "source",
                                    point.get("sample_name"),
                                    point.get("repeat_index"),
                                    line.get("line_id", line_index),
                                    line.get("element"),
                                    line.get("wavelength_nm"),
                                    None,
                                    point.get("value"),
                                    None,
                                    "legacy_2_0_2",
                                    point.get("peak"),
                                    point.get("back"),
                                    "",  # 旧 DAT/PDT 原矩阵未保存单位，不推测。
                                    identifier, None, None, None, None, None, None, None, None,
                                ]
                            )
                else:
                    raise PostProcessingError(
                        "postprocessing_result_required", "该来源没有可导出的结果矩阵，请先分析或重算，再选择重算批次"
                    )
                if len(rows) == source_row_count:
                    raise PostProcessingError(
                        "postprocessing_export_empty", "所选来源没有可导出的数值", details={"source_id": identifier}
                    )
            return rows[0], rows[1:]
        header = ["source_id", "source_sha256", "measure_time", "ccd", "frame_index", "point_index", "value"]
        rows = []
        for identifier in record_ids:
            source_row_count = len(rows)
            kind_name, value = self.repository._split(identifier)
            if kind_name == "raw":
                row = self.repository._raw(identifier, db)
                digest = row["burn_sha256"]
                if (digest and _sha(row["burn_adcs_blob"] or b"") != digest) or any(
                    item.get("phase") == "burn" for item in json.loads(row["bad_frame_indices_json"] or "[]")
                ):
                    raise PostProcessingError("postprocessing_frame_integrity_failed", "原始帧损坏或 SHA-256 校验失败", status_code=409)
                frames, _, ccd_count, points = self.repository._raw_frames(row, "burn")
                indices = json.loads(row["ccd_indices_json"] or "[]")
                layout_indices = json.loads(row["layout_json"] or "{}").get("ccd_indices")
                if (not isinstance(indices, list) or len(indices) != ccd_count
                        or any(type(index) is not int or index < 0 for index in indices)
                        or len(set(indices)) != ccd_count or (layout_indices and layout_indices != indices)):
                    raise PostProcessingError("postprocessing_ccd_indices_invalid", "原始谱图的 CCD 编号与布局不一致", status_code=409)
                if kind == "processed_intensity":
                    for ccd in range(ccd_count):
                        values = [[frame[ccd][point] for frame in frames] for point in range(points)]
                        for point, values_at_point in enumerate(values):
                            rows.append(
                                [
                                    identifier,
                                    row["source_sha256"],
                                    row["measure_time"],
                                    indices[ccd],
                                    "mean",
                                    point,
                                    sum(values_at_point) / len(values_at_point),
                                    None,
                                ]
                            )
                else:
                    for frame_index, frame in enumerate(frames, start=1):
                        for ccd in range(ccd_count):
                            for point, value_at_point in enumerate(frame[ccd]):
                                rows.append(
                                    [
                                        identifier,
                                        row["source_sha256"],
                                        row["measure_time"],
                                        indices[ccd],
                                        frame_index,
                                        point,
                                        value_at_point,
                                        None,
                                    ]
                                )
            elif kind_name == "sample":
                rows.extend(self._sample_intensity_rows(db, identifier, value, kind))
            else:
                raise PostProcessingError("postprocessing_intensity_source_invalid", "强度导出需要原始谱图或采集样品")
            if len(rows) == source_row_count:
                raise PostProcessingError(
                    "postprocessing_export_empty", "所选来源没有可导出的数值", details={"source_id": identifier}
                )
        if any(row[-1] is not None for row in rows):
            header.append("angle_deg")
        else:
            for row in rows:
                row.pop()
        return header, rows

    def _sample_intensity_rows(self, db: sqlite3.Connection, identifier: str, value: str, kind: str):
        if not value.isdecimal():
            raise PostProcessingError("postprocessing_record_invalid", "样品记录 ID 无效", details={"source_id": identifier})
        raw = kind == "raw_intensity"
        try:
            snapshot = self.acquisition.intensity_snapshot(db, int(value), include_frames=raw)
        except AcquisitionError as exc:
            code = {
                "acquisition_sample_not_found": "postprocessing_sample_not_found",
                "acquisition_band_integrity_failed": "postprocessing_mean_integrity_failed",
            }.get(exc.code, exc.code)
            raise PostProcessingError(
                code, exc.message, status_code=404 if exc.status_code == 404 else 409,
                details=exc.details | {"source_id": identifier},
            ) from exc
        sample, bands = snapshot["sample"], snapshot["bands"]
        if raw:
            frames = [frame for frame in snapshot["frames"] if frame["phase"] == "burn"]
            if not frames:
                raise PostProcessingError(
                    "postprocessing_raw_frames_unavailable", "该样品未保存原始帧，请选择处理后强度导出",
                    details={"source_id": identifier},
                )
            multiple = bool((snapshot["turns"] or {}).get("multiple"))
            shape = {(band.get("turn_index") if multiple else None, band["ccd_index"]): band["points_count"]
                     for band in bands}
            frames_by_band = {}
            for frame in frames:
                key = (frame.get("turn_index") if multiple else None, frame["ccd_index"])
                points = frame.get("points") or []
                if frame["damaged"] or not points or len(points) != shape.get(key):
                    raise PostProcessingError(
                        "postprocessing_frame_integrity_failed", "原始帧损坏或与 CCD 布局不一致", status_code=409,
                        details={"source_id": identifier},
                    )
                frames_by_band.setdefault(key, []).append(frame["frame_index"])
                for point, actual in enumerate(points):
                    yield [identifier, sample["result_sha256"], sample["completed_at"], frame["ccd_index"],
                           frame["frame_index"], point, actual, frame.get("angle_deg")]
            if multiple and any(frames_by_band.get(key) != list(range(sample["burn_frame_count"])) for key in shape):
                raise PostProcessingError(
                    "postprocessing_frame_integrity_failed", "样品转角原始帧不完整", status_code=409,
                    details={"source_id": identifier},
                )
            return
        for band in bands:
            for point, actual in enumerate(band["mean_points"]):
                yield [identifier, sample["result_sha256"], None, band["ccd_index"], "mean", point, actual,
                       band.get("angle_deg")]

    @staticmethod
    def _encode(rows: list[list[Any]], fmt: str) -> tuple[bytes, str, str]:
        if fmt not in {"txt", "csv", "excel"}:
            raise PostProcessingError("postprocessing_export_format_invalid", "导出格式必须为 txt、csv 或 excel")
        if fmt in {"txt", "csv"}:
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, delimiter="\t" if fmt == "txt" else ",", lineterminator="\n")
            writer.writerows(rows)
            content = ("\ufeff" + stream.getvalue()).encode("utf-8")
            return (
                content,
                "text/plain; charset=utf-8" if fmt == "txt" else "text/csv; charset=utf-8",
                ".txt" if fmt == "txt" else ".csv",
            )
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<?mso-application progid="Excel.Sheet"?>',
            (
                '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" '
                'xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet"><Worksheet '
                'ss:Name="Matrix"><Table>'
            ),
        ]
        for row in rows:
            cells = []
            for value in row:
                value_type = "Number" if isinstance(value, (int, float)) and not isinstance(value, bool) else "String"
                cells.append(
                    f'<Cell><Data ss:Type="{value_type}">{_xml_escape(value if value is not None else "")}</Data></Cell>'
                )
            parts.append("<Row>" + "".join(cells) + "</Row>")
        parts.append("</Table></Worksheet></Workbook>")
        return "".join(parts).encode("utf-8"), "application/vnd.ms-excel", ".xls"

    @staticmethod
    def _atomic_write(directory: Path, requested_name: str, content: bytes, extension: str, strategy: str,
                      *, transaction: ExitStack | None = None) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        safe_name = Path(requested_name).name or "s18-export"
        if not safe_name.lower().endswith(extension):
            safe_name += extension
        try:
            return publish_export(directory, safe_name, content, extension, strategy, transaction=transaction)
        except FileExistsError as exc:
            raise PostProcessingError(
                "postprocessing_export_exists",
                "目标文件已存在",
                status_code=409,
                details={"path": str(directory / safe_name)},
            ) from exc

    def export(self, payload: dict[str, Any], actor_user_id: int | None = None) -> dict[str, Any]:
        record_ids = list(dict.fromkeys(str(value) for value in payload.get("record_ids") or []))
        if not record_ids:
            raise PostProcessingError("postprocessing_selection_empty", "至少选择一个导出源")
        kind, fmt = str(payload.get("kind")), str(payload.get("format"))
        output_directory = str(payload.get("output_directory") or "")
        if not output_directory.strip():
            raise PostProcessingError("postprocessing_output_directory_required", "必须提供输出目录")
        directory = Path(output_directory).expanduser()
        requested_name = str(payload.get("filename") or f"s18-{kind}")
        strategy = str(payload.get("same_name_strategy") or "suffix")
        export_id = f"s18-export-{uuid.uuid4().hex}"
        request_key = payload.get("idempotency_key")
        parameters = (_json(record_ids), kind, fmt, str(directory), requested_name, strategy)
        fingerprint = _sha(["postprocessing.export", actor_user_id, request_key] if request_key else [export_id])
        def registered(db: sqlite3.Connection) -> bool:
            return db.execute(
                "SELECT 1 FROM postprocessing_exports WHERE id=? AND status='completed'", (export_id,)
            ).fetchone() is not None

        with export_transaction(self.database, registered) as (files, db):
            if request_key:
                existing = db.execute(
                    "SELECT * FROM postprocessing_exports WHERE input_sha256=?", (fingerprint,)
                ).fetchone()
                if existing is not None:
                    saved = tuple(existing[field] for field in (
                        "source_record_ids_json", "kind", "format", "output_directory", "requested_name", "same_name_strategy"
                    ))
                    if saved != parameters:
                        raise PostProcessingError(
                            "postprocessing_export_key_conflict", "该导出请求键已用于其他参数", status_code=409
                        )
                    return self.repository._export_dict(existing)
            header, data = self._rows_for_export(record_ids, kind, db)
            if not data:
                raise PostProcessingError("postprocessing_export_empty", "所选来源没有可导出的数值")
            content, media_type, extension = self._encode([header, *data], fmt)
            content_hash = _sha(content)
            target = self._atomic_write(directory, requested_name, content, extension, strategy, transaction=files)
            report = {
                "row_count": len(data),
                "column_count": len(header),
                "media_type": media_type,
                "encoding": "utf-8-bom" if fmt in {"txt", "csv"} else "utf-8",
                "atomic": True,
            }
            if kind == "raw_intensity":
                report["frame_index_base"] = {
                    source: 1 if source.startswith("raw:") else 0 for source in record_ids
                }
            db.execute(
                (
                    "INSERT INTO postprocessing_exports(id,input_sha256,status,source_record_ids_json"
                    ",kind,format,output_directory,requested_name,actual_path,same_name_strategy,cont"
                    "ent_sha256,byte_length,report_json,created_by,created_at,completed_at) VALUES "
                    "(?,?, 'completed',?,?,?,?,?,?,?,?,?,?,?,?,?)"
                ),
                (
                    export_id,
                    fingerprint,
                    *parameters[:-1],
                    str(target),
                    strategy,
                    content_hash,
                    len(content),
                    _json(report),
                    actor_user_id,
                    utc_now(),
                    utc_now(),
                ),
            )
            db.execute(
                (
                    "INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json"
                    ",created_at) VALUES (?, 'postprocessing.export', 'postprocessing', NULL, ?, ?)"
                ),
                (
                    actor_user_id,
                    _json(report | {"export_id": export_id, "path": str(target), "sha256": content_hash}),
                    utc_now(),
                ),
            )
            return {
                "id": export_id,
                "status": "completed",
                "input_sha256": fingerprint,
                "path": str(target),
                "content_sha256": content_hash,
                "byte_length": len(content),
                "report": report,
            }
