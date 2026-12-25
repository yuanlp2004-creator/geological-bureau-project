from __future__ import annotations
import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from ...db import Database, utc_now
from ..legacy_migration import LegacyMigrationError, LegacyMigrationService, file_family
from .parsing import SpectrumParser
from .queries import SpectrumSources
from .reader import SpectrumAccessReader
from .records import _run_dict
from .staging import SpectrumStaging, copy_staged_bands, finish_commit
from .values import SUPPORTED_FORMATS


class SpectrumMigrationService:
    def evaporation_curve(self, identifier: int) -> dict:
        from .timecurve import evaporation_curve
        return evaporation_curve(self, identifier)

    def evaporation_records(self) -> list[dict]:
        with self.database.read() as db:
            return self.source_records(db, ('edt',))

    def opened_records(self, source_sha256: str) -> list[dict]:
        with self.database.read() as db:
            rows = [dict(row) for row in db.execute(
                'SELECT id,format,sample_name,sample_no,record_index,layout_json,ignition_json '
                'FROM spectrum_bands WHERE source_sha256=? ORDER BY record_index', (source_sha256,))]
            return SpectrumSources(db).numbered_sources(rows)

    def __init__(self, database: Database) -> None:
        self.database = database
        self.parsing = SpectrumParser()
        self.reader = SpectrumAccessReader()
        self.staging = SpectrumStaging(database)

    def diagnostics(self) -> dict[str, Any]:
        diagnostic = LegacyMigrationService(self.database).diagnostics()
        return {
            **diagnostic,
            "formats": sorted(SUPPORTED_FORMATS),
            "layout_tables": ["LAYOUT", "CCD_BAND"],
            "read_only": True,
            "streaming_blobs": True,
            "parser_version": "s08-spectrum-2",
        }

    @staticmethod
    def source_record(connection, identifier: int) -> dict[str, Any]:
        """Public immutable source snapshot for downstream read-only adaptation."""
        row = SpectrumSources(connection).get(identifier)
        if row is None:
            raise LegacyMigrationError("spectrum_record_not_found", "旧谱记录不存在")
        return dict(row)

    @staticmethod
    def file_names(connection) -> dict[str, str]:
        """Immutable display names from committed import provenance; never open the source files."""
        names = {}
        for row in connection.execute("SELECT source_json FROM spectrum_migration_runs WHERE status='committed'"):
            source = json.loads(row['source_json'])
            if source.get('sha256') and source.get('path'):
                names[source['sha256']] = source['path'].replace('\\', '/').rsplit('/', 1)[-1]
        return names

    @staticmethod
    def source_records(connection, formats: tuple[str, ...], *, include_ignition: bool = False) -> list[dict[str, Any]]:
        marks = ",".join("?" for _ in formats)
        names = SpectrumMigrationService.file_names(connection)
        ignition = (",ignition_json, (SELECT committed_at FROM spectrum_migration_runs "
                    "WHERE id=spectrum_bands.import_run_id) AS imported_at") if include_ignition else ""
        return SpectrumSources(connection).numbered_sources([
            dict(row) | {'source_filename': names.get(row['source_sha256'])}
            for row in connection.execute(
                (
                    f"SELECT id,format,sample_name,band_name,band_id,source_sha256,record_index,sample_no,measure_time{ignition} FROM "
                    f"spectrum_bands WHERE format IN ({marks}) ORDER BY id"
                ),
                formats,
            )
        ])

    def stage(self, path_value: str, actor_user_id: int) -> dict[str, Any]:
        return self._ingest(path_value, actor_user_id, direct=False)

    def open_file(
        self, path_value: str, actor_user_id: int, *, preview: Callable[[dict], None] | None = None
    ) -> dict[str, Any]:
        """Validate and save a direct open without a second durable ADC copy."""
        return self._ingest(path_value, actor_user_id, direct=True, preview=preview)

    def _ingest(
        self, path_value: str, actor_user_id: int, *, direct: bool, preview: Callable[[dict], None] | None = None
    ) -> dict[str, Any]:
        path = Path(path_value).expanduser()
        fmt = path.suffix.lower().lstrip(".")
        if fmt not in SUPPORTED_FORMATS:
            raise LegacyMigrationError(
                "spectrum_source_extension_invalid", "谱文件扩展名必须是 .cdt、.cmt、.edt 或 .wdt"
            )
        source = self._source_snapshot(path)
        fingerprint = source["sha256"]
        with self.database.read() as db:
            existing = db.execute(
                "SELECT * FROM spectrum_migration_runs WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
            if existing is not None and existing["status"] == "committed":
                result = _run_dict(existing, include_staging=not direct)
                result["already_committed"] = True
                return result
        if preview and fmt == "cmt":
            def first_band(partial: dict) -> None:
                records = self.parsing._normalize(partial, fmt)["_records"]
                if records:
                    preview({**records[0], "source_sha256": fingerprint})

            access, reader = self.reader.read(path, source, preview=first_band)
        else:
            access, reader = self.reader.read(path, source)
        bundle_value = access.get("_streaming_bundle")

        def verify_source() -> None:
            if source != self._source_snapshot(path):
                raise LegacyMigrationError("spectrum_source_changed", "只读解析期间谱文件发生变化，已中止")

        try:
            return self.staging._stage_streaming(
                access, reader, source, fmt, actor_user_id, direct=direct, verify_source=verify_source
            )
        finally:
            if bundle_value:
                bundle = Path(str(bundle_value)).resolve()
                temporary_root = Path(tempfile.gettempdir()).resolve()
                if bundle.name.startswith("geospectrum-s08-") and temporary_root in bundle.parents:
                    shutil.rmtree(bundle, ignore_errors=True)

    @staticmethod
    def _source_snapshot(path: Path) -> dict[str, Any]:
        try:
            stat = path.stat()
            if file_family(path) == "work":
                raise LegacyMigrationError("spectrum_work_file", "新版谱图文件无需迁移，请在谱图查看或对应业务页面打开")
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256")
        except OSError as exc:
            raise LegacyMigrationError(
                "spectrum_source_unreadable", f"无法读取谱文件：{path}", details={"reason": str(exc)}
            ) from exc
        return {
            "path": str(path.resolve()),
            "name": path.name,
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "sha256": digest.hexdigest(),
        }

    def commit(self, run_id: str, actor_user_id: int) -> dict[str, Any]:
        with self.database.read() as db:
            row = db.execute("SELECT * FROM spectrum_migration_runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise LegacyMigrationError("spectrum_run_not_found", "谱迁移任务不存在", status_code=404)
            if row["status"] == "committed":
                result = _run_dict(row)
                result["already_committed"] = True
                return result
            source = json.loads(row["source_json"])
            fingerprint = row["fingerprint"]
        current = self._source_snapshot(Path(source["path"]))
        if current != source:
            raise LegacyMigrationError(
                "spectrum_source_changed_since_stage",
                "源文件在暂存后发生变化，请重新暂存",
                details={"before": source, "current": current},
            )
        try:
            with self.database.write() as db:
                db.execute("BEGIN IMMEDIATE")
                latest = db.execute("SELECT * FROM spectrum_migration_runs WHERE id=?", (run_id,)).fetchone()
                if latest is not None and latest["status"] == "committed":
                    return {**_run_dict(latest), "already_committed": True}
                if latest is None or latest["source_json"] != row["source_json"] or latest["updated_at"] != row["updated_at"]:
                    raise LegacyMigrationError("spectrum_stage_changed", "暂存内容已更改，请刷新并核对后再提交", status_code=409)
                if db.execute("SELECT 1 FROM spectrum_bands WHERE source_sha256=? LIMIT 1", (fingerprint,)).fetchone():
                    raise LegacyMigrationError(
                        "spectrum_source_already_imported", "该谱文件已由其他迁移任务提交", status_code=409
                    )
                report = json.loads(row["report_json"])
                record_count = int(report["record_count"])
                copy_staged_bands(db, run_id, fingerprint, row["format"], record_count)
                finish_commit(db, run_id, fingerprint, actor_user_id, report, record_count)
        except Exception as exc:
            code = exc.code if isinstance(exc, LegacyMigrationError) else "spectrum_commit_failed"
            message = exc.message if isinstance(exc, LegacyMigrationError) else str(exc)
            with self.database.write() as db:
                db.execute(
                    "UPDATE spectrum_migration_runs SET status='failed', error_code=?, error_message=?, updated_at=? "
                    "WHERE id=? AND status!='committed' AND updated_at=?",
                    (code, message[:1000], utc_now(), run_id, row["updated_at"]),
                )
            if isinstance(exc, LegacyMigrationError):
                raise
            raise LegacyMigrationError(
                "spectrum_commit_failed", "谱文件提交失败，已完整回滚", details={"reason": message}
            ) from exc
        return self.get(run_id, already_committed=False)

    def get(self, run_id: str, *, already_committed: bool | None = None) -> dict[str, Any]:
        with self.database.read() as db:
            row = db.execute("SELECT * FROM spectrum_migration_runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise LegacyMigrationError("spectrum_run_not_found", "谱迁移任务不存在", status_code=404)
            result = _run_dict(row)
            result["already_committed"] = bool(already_committed)
            return result

    def list(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.database.read() as db:
            rows = db.execute(
                "SELECT * FROM spectrum_migration_runs ORDER BY created_at DESC LIMIT ?", (max(1, min(100, limit)),)
            ).fetchall()
            return [_run_dict(row, include_staging=False) for row in rows]
