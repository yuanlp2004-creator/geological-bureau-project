from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from collections.abc import Iterable
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..db import Database, utc_now
from .offline_help import HELP_TOPICS, HELP_TOPIC_ALIASES


class MaintenanceError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 422, details: dict[str, Any] | None = None):
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        super().__init__(message)

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class MaintenanceService:
    """SQLite maintenance operations with isolated verification and append-only records."""

    SAMPLE_TABLES = (
        ("dispersion_task_frames", "points_blob"),
        ("acquisition_frames", "points_blob"),
        ("acquisition_sample_bands", "mean_blob"),
        ("hardware_frames", "points_blob"),
        ("mercury_frames", "points_blob"),
    )
    ENTITY_TABLES = (
        "users",
        "methods",
        "method_versions",
        "sample_queues",
        "acquisition_tasks",
        "acquisition_samples",
        "analysis_runs",
        "reports",
        "report_exports",
        "audit_events",
    )
    ERROR_TOPIC_PREFIXES = (
        (("WORK_FILE_", "SAMPLE_WORK_FILE_", "DISPERSION_WORK_FILE_", "EVAPORATION_WORK_FILE_",
          "ANALYSIS_FILE_MISMATCH", "ANALYSIS_FILE_INVALID"), "files"),
        (("WORK_PATH_", "DATA_LOCATION_"), "devices"),
        (("ANALYSIS_FILE_",), "postprocessing"),
        (("ANALYSIS_CAPTURE_SATURATED", "ANALYSIS_CURVE_OUT_OF_RANGE", "ANALYSIS_CONTENT_OUT_OF_RANGE",
          "SPECTRUM_CONCENTRATION_"), "concentration"),
        (("ACTIVATION_", "SUPPORT_"), "about"),
        (("SPECTRUM_MIGRATION",), "spectrum-migration"),
        (("RESULT_MIGRATION", "LEGACY_RESULT"), "result-migration"),
        (("HARDWARE",), "hardware-acquisition"),
        (("MERCURY",), "mercury-calibration"),
        (("DISPERSION",), "dispersion"),
        (("POSTPROCESSING", "RECALCULATION", "EDT", "CMT", "PDT"), "postprocessing"),
        (("SPECTRUM",), "spectra"),
        (("ANALYSIS", "CURVE", "QC", "CALCULATION"), "analysis"),
        (("ACQUISITION", "DEVICE", "SERIAL"), "devices"),
        (("SAMPLE",), "samples"),
        (("METHOD", "SPECTRAL_LINE"), "methods"),
        (("REPORT", "PRINT", "EXPORT"), "reports"),
        (("MAINTENANCE", "BACKUP"), "maintenance"),
        (("AUTH", "USER", "ROLE", "PERMISSION", "SESSION", "AUDIT"), "administration"),
        (("MIGRATION", "LEGACY", "DIRECT"), "migration"),
        (("HELP",), "errors"),
    )

    def __init__(self, database: Database, runtime_log_path: Path | None = None):
        self.database = database
        self.runtime_log_path = runtime_log_path

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def _table_columns(self, connection: sqlite3.Connection, table: str) -> set[str]:
        return {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}

    def _snapshot(self, connection: sqlite3.Connection) -> dict[str, Any]:
        tables = {
            str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        counts: dict[str, int] = {}
        for table in self.ENTITY_TABLES:
            if table in tables:
                counts[table] = int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        blobs: list[dict[str, Any]] = []
        for table, column in self.SAMPLE_TABLES:
            if table not in tables or column not in self._table_columns(connection, table):
                continue
            rows = connection.execute(
                f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL ORDER BY rowid LIMIT 5"
            ).fetchall()
            for row in rows:
                payload = bytes(row[1])
                blobs.append(
                    {
                        "table": table,
                        "rowid": int(row[0]),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                        "byte_length": len(payload),
                    }
                )
        return {"entity_counts": counts, "blob_samples": blobs}

    def _verify_path(self, path: Path, expected: dict[str, Any] | None = None) -> dict[str, Any]:
        if not path.exists() or not path.is_file():
            raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "备份文件不存在", 404, {"path": str(path)})
        try:
            # Online backups are standalone snapshots. Verify the same bytes
            # covered by the file hash, even if a WAL sidecar is present.
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA foreign_keys = ON")
                integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
                foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
                snapshot = self._snapshot(connection)
        except (OSError, sqlite3.DatabaseError) as exc:
            raise MaintenanceError("MAINTENANCE_BACKUP_VERIFY", "备份校验失败", 422, {"reason": str(exc)}) from exc
        if integrity != "ok" or foreign_keys:
            raise MaintenanceError(
                "MAINTENANCE_BACKUP_VERIFY",
                "备份完整性或外键校验失败",
                422,
                {"integrity": integrity, "foreign_key_errors": len(foreign_keys)},
            )
        if expected:
            if snapshot != {
                "entity_counts": expected.get("entity_counts", {}),
                "blob_samples": expected.get("blob_samples", []),
            }:
                raise MaintenanceError(
                    "MAINTENANCE_BACKUP_VERIFY",
                    "备份实体计数或 BLOB 抽样哈希不一致",
                    422,
                    {"expected": expected, "actual": snapshot},
                )
        return {"integrity": integrity, "foreign_keys": 1, **snapshot}

    def _verify_backup_hash(self, path: Path, expected: str) -> str:
        try:
            actual = self._sha256(path)
        except FileNotFoundError as exc:
            raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "备份文件不存在", 404, {"path": str(path)}) from exc
        except OSError as exc:
            raise MaintenanceError("MAINTENANCE_BACKUP_VERIFY", "备份校验失败", 422, {"reason": str(exc)}) from exc
        if actual != expected:
            raise MaintenanceError(
                "MAINTENANCE_BACKUP_VERIFY",
                "备份文件 SHA-256 与记录不一致",
                422,
                {"expected_sha256": expected, "actual_sha256": actual},
            )
        return actual

    def _record_operation(
        self, operation: str, status: str, details: dict[str, Any], actor_user_id: int | None = None,
        *, transaction: sqlite3.Connection | None = None,
    ) -> str:
        operation_id = str(uuid.uuid4())
        with (self.database.write() if transaction is None else nullcontext(transaction)) as connection:
            connection.execute(
                (
                    "INSERT INTO maintenance_operations(id, operation, status, details_json, "
                    "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (operation_id, operation, status, self._json(details), actor_user_id, utc_now()),
            )
        return operation_id

    def status(self) -> dict[str, Any]:
        wal = self.database.path.with_name(self.database.path.name + "-wal")
        with self.database.read() as connection:
            backups = self._list_backups(connection)
            operations = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM maintenance_operations ORDER BY created_at DESC LIMIT 20"
                ).fetchall()
            ]
        for row in operations:
            row["details"] = json.loads(row.pop("details_json"))
        return {
            "database_path": str(self.database.path),
            "database_bytes": self.database.path.stat().st_size if self.database.path.exists() else 0,
            "wal_bytes": wal.stat().st_size if wal.exists() else 0,
            "integrity": "unchecked",
            "foreign_key_errors": None,
            "backups": backups,
            "operations": operations,
        }

    def list_backups(self) -> list[dict[str, Any]]:
        with self.database.read() as connection:
            return self._list_backups(connection)

    @staticmethod
    def _list_backups(connection: sqlite3.Connection) -> list[dict[str, Any]]:
        backups = []
        for row in connection.execute("SELECT * FROM maintenance_backups ORDER BY created_at DESC LIMIT 20"):
            backup = dict(row)
            for key in ("entity_counts_json", "blob_samples_json"):
                backup[key[:-5]] = json.loads(backup.pop(key))
            backups.append(backup)
        return backups

    def backup(
        self,
        output_directory: str,
        filename: str | None = None,
        retention_days: int = 30,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        if retention_days < 1 or retention_days > 3650:
            raise MaintenanceError("MAINTENANCE_RETENTION", "保留天数必须在 1 到 3650 之间")
        destination = Path(output_directory).expanduser()
        if not destination.is_absolute():
            destination = self.database.path.resolve().parent / destination
        destination = destination.resolve()
        try:
            destination.mkdir(parents=True, exist_ok=True)
            if not os.access(destination, os.W_OK):
                raise PermissionError("backup directory is not writable")
        except OSError as exc:
            raise MaintenanceError(
                "MAINTENANCE_PERMISSION", "备份目录不可写", 403, {"path": str(destination), "reason": str(exc)}
            ) from exc
        if destination.resolve() == self.database.path.resolve().parent:
            raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "备份目录不能与数据库目录相同")
        stamp = self._now().strftime("%Y%m%dT%H%M%SZ")
        if filename and (filename != Path(filename).name or filename in {".", ".."}):
            raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "备份文件名不能包含目录")
        target = destination / (filename or f"geospectrum-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3")
        if target.exists():
            raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "备份文件已存在", 409, {"path": str(target)})
        temporary = destination / f".{target.name}.{uuid.uuid4().hex}.tmp"
        publishing = False
        try:
            with self.database.read() as source:
                source.execute("BEGIN")
                source_snapshot = self._snapshot(source)
                replica = sqlite3.connect(temporary)
                try:
                    source.backup(replica)
                    replica.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    replica.commit()
                finally:
                    replica.close()
            verification = self._verify_path(temporary, source_snapshot)
            backup_hash = self._sha256(temporary)
            snapshot = temporary.stat()
            created = utc_now()
            expires = (self._now() + timedelta(days=retention_days)).isoformat(timespec="milliseconds")
            backup_id = str(uuid.uuid4())
            result = {
                "id": backup_id,
                "kind": "online",
                "backup_path": str(target),
                "created_at": created,
                "retention_expires_at": expires,
                "verification": verification,
                "backup_sha256": backup_hash,
                "byte_length": snapshot.st_size,
            }
            with self.database.write() as connection:
                # Serialize publication with retention, after the expensive checks.
                connection.execute("BEGIN IMMEDIATE")
                if target.exists() or target.is_symlink():
                    raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "备份文件已存在", 409, {"path": str(target)})
                connection.execute(
                    (
                        "INSERT INTO maintenance_backups(id, kind, source_path, backup_path, "
                        "source_sha256, backup_sha256, byte_length, integrity, foreign_keys, "
                        "entity_counts_json, blob_samples_json, retention_expires_at, status, "
                        "created_by, created_at, completed_at) VALUES (?, 'online', ?, ?, ?, ?, ?, ?, ?, "
                        "?, ?, ?, 'completed', ?, ?, ?)"
                    ),
                    (
                        backup_id,
                        str(self.database.path),
                        str(target),
                        "",  # Historical column. The live main file omits committed WAL data.
                        backup_hash,
                        snapshot.st_size,
                        verification["integrity"],
                        verification["foreign_keys"],
                        self._json(verification["entity_counts"]),
                        self._json(verification["blob_samples"]),
                        expires,
                        actor_user_id,
                        created,
                        created,
                    ),
                )
                self._record_operation(
                    "backup", "completed", {"backup_id": backup_id, "path": str(target), "verification": verification},
                    actor_user_id, transaction=connection,
                )
                # Never replace a file created between the existence check and publication.
                publishing = True
                if os.name == "nt":
                    temporary.rename(target)
                else:
                    os.link(temporary, target)
            return result
        except Exception as exc:
            if publishing:
                # A failure reported after COMMIT may still have persisted both records.
                with self.database.read() as connection:
                    if connection.execute("SELECT 1 FROM maintenance_backups WHERE id=?", (backup_id,)).fetchone():
                        return result
                if (target.is_file() and not target.is_symlink() and os.path.samestat(snapshot, target.stat())
                        and self._sha256(target) == backup_hash):
                    target.unlink()
            if not isinstance(exc, (OSError, sqlite3.DatabaseError)):
                raise
            raise MaintenanceError("MAINTENANCE_BACKUP_VERIFY", "在线备份失败", 422, {"reason": str(exc)}) from exc
        finally:
            temporary.unlink(missing_ok=True)

    def verify_backup(self, backup_id: str) -> dict[str, Any]:
        with self.database.read() as connection:
            row = connection.execute("SELECT * FROM maintenance_backups WHERE id=?", (backup_id,)).fetchone()
        if row is None:
            raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "未找到备份记录", 404, {"id": backup_id})
        source = Path(row["backup_path"])
        backup_hash = self._verify_backup_hash(source, row["backup_sha256"])
        verification = self._verify_path(
            source,
            {
                "entity_counts": json.loads(row["entity_counts_json"]),
                "blob_samples": json.loads(row["blob_samples_json"]),
            },
        )
        return {
            "id": backup_id,
            "backup_path": row["backup_path"],
            "verification": verification,
            "backup_sha256": backup_hash,
        }

    def restore_rehearsal(self, backup_id: str, actor_user_id: int | None = None) -> dict[str, Any]:
        with self.database.read() as connection:
            row = connection.execute("SELECT * FROM maintenance_backups WHERE id=?", (backup_id,)).fetchone()
        if row is None:
            raise MaintenanceError("MAINTENANCE_BACKUP_PATH", "未找到备份记录", 404, {"id": backup_id})
        source = Path(row["backup_path"])
        fd, isolated_name = tempfile.mkstemp(prefix="geospectrum-restore-", suffix=".sqlite3")
        os.close(fd)
        isolated = Path(isolated_name)
        try:
            self._verify_backup_hash(source, row["backup_sha256"])
            shutil.copy2(source, isolated)
            self._verify_backup_hash(isolated, row["backup_sha256"])
            try:
                verification = self._verify_path(
                    isolated,
                    {
                        "entity_counts": json.loads(row["entity_counts_json"]),
                        "blob_samples": json.loads(row["blob_samples_json"]),
                    },
                )
            except MaintenanceError as exc:
                raise MaintenanceError(
                    "MAINTENANCE_RESTORE_VERIFY", "恢复演练校验失败，当前数据库未切换", 422, {"cause": exc.detail()}
                ) from exc
            operation_id = self._record_operation(
                "restore_rehearsal", "completed", {"backup_id": backup_id, "verification": verification}, actor_user_id
            )
            return {
                "backup_id": backup_id,
                "operation_id": operation_id,
                "status": "verified",
                "verification": verification,
            }
        except MaintenanceError as exc:
            self._record_operation(
                "restore_rehearsal",
                "failed",
                {"backup_id": backup_id, "code": exc.code, "message": exc.message},
                actor_user_id,
            )
            raise
        finally:
            isolated.unlink(missing_ok=True)

    def checkpoint(self, mode: str = "PASSIVE", actor_user_id: int | None = None) -> dict[str, Any]:
        normalized = mode.upper()
        if normalized not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
            raise MaintenanceError("MAINTENANCE_CHECKPOINT", "不支持的 WAL checkpoint 模式")
        with self.database.write() as connection:
            result = [int(value) for value in connection.execute(f"PRAGMA wal_checkpoint({normalized})").fetchone()]
        busy, pages, written = result
        remaining = max(0, pages - written)
        status = "blocked" if busy or remaining or pages < 0 else "completed"
        details = {"mode": normalized, "result": result, "remaining_pages": remaining, "busy": bool(busy)}
        operation_id = self._record_operation("checkpoint", status, details, actor_user_id)
        return {"operation_id": operation_id, "status": status, **details}

    def optimize(self, actor_user_id: int | None = None) -> dict[str, Any]:
        with self.database.write() as connection:
            result = connection.execute("PRAGMA optimize").fetchall()
        operation_id = self._record_operation(
            "optimize", "completed", {"result": [list(row) for row in result]}, actor_user_id
        )
        return {"operation_id": operation_id, "result": [list(row) for row in result]}

    def reclaim(self, actor_user_id: int | None = None) -> dict[str, Any]:
        # Hold the application's writer slot across both snapshots. VACUUM
        # itself must run outside a SQLite transaction, before any DML.
        with self.database.write() as connection:
            before = self._snapshot(connection)
            free_before = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
            connection.execute("VACUUM")
            after = self._snapshot(connection)
            free_after = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
        if before != after:
            raise MaintenanceError(
                "MAINTENANCE_RECLAIM_VERIFY",
                "空间回收改变了实体计数或 BLOB 哈希",
                422,
                {"before": before, "after": after},
            )
        operation_id = self._record_operation(
            "reclaim",
            "completed",
            {"freelist_before": free_before, "freelist_after": free_after, "snapshot": after},
            actor_user_id,
        )
        return {
            "operation_id": operation_id,
            "freelist_before": free_before,
            "freelist_after": free_after,
            "snapshot": after,
        }

    def retention(self, actor_user_id: int | None = None) -> dict[str, Any]:
        now = self._now().isoformat(timespec="milliseconds")
        removed: list[str] = []
        skipped: list[dict[str, str]] = []
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT id, backup_path, backup_sha256, byte_length, retention_expires_at, status "
                "FROM maintenance_backups WHERE kind='online' ORDER BY rowid DESC"
            ).fetchall()
        # A path can be reused. Only its last registered snapshot can own the file.
        seen: set[Path] = set()
        for row in rows:
            path = Path(row["backup_path"])
            if path in seen:
                continue
            seen.add(path)
            if not row["retention_expires_at"] or row["retention_expires_at"] >= now or row["status"] == "failed":
                continue
            try:
                if not path.is_file():
                    continue
                before = path.stat()
                if (not path.is_absolute() or path.is_symlink() or path.resolve() != path
                        or path.samefile(self.database.path) or before.st_size != row["byte_length"]
                        or self._sha256(path) != row["backup_sha256"]):
                    skipped.append({"id": row["id"], "reason": "backup_file_changed"})
                    continue
                with self.database.write() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    latest = connection.execute(
                        "SELECT id, retention_expires_at FROM maintenance_backups "
                        "WHERE backup_path=? COLLATE NOCASE ORDER BY rowid DESC LIMIT 1", (str(path),)
                    ).fetchone()
                    after = path.stat()
                    if (not latest or latest["id"] != row["id"] or latest["retention_expires_at"] != row["retention_expires_at"]
                            or path.is_symlink() or not os.path.samestat(before, after)
                            or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
                        skipped.append({"id": row["id"], "reason": "backup_file_changed"})
                        continue
                    path.unlink()
                    removed.append(str(path))
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise MaintenanceError(
                    "MAINTENANCE_RETENTION", "备份保留清理失败", 422, {"path": str(path), "reason": str(exc)}
                ) from exc
        details = {"removed": removed, "skipped": skipped}
        operation_id = self._record_operation("retention", "completed", details, actor_user_id)
        return {"operation_id": operation_id, **details}

    def _remove_old_files(self, paths: Iterable[Path], cutoff: datetime) -> list[str]:
        # Backups may live in the log or temp folder under a user-chosen name.
        # Only retention() may remove them, after verifying ownership and expiry.
        removed: list[str] = []
        with self.database.write() as connection:
            connection.execute("BEGIN IMMEDIATE")
            backups = {Path(row[0]) for row in connection.execute("SELECT backup_path FROM maintenance_backups")}
            for path in paths:
                if (path.is_file() and not path.is_symlink() and path.resolve() not in backups
                        and datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < cutoff):
                    path.unlink(missing_ok=True)
                    removed.append(str(path))
        return removed

    def cleanup_logs(self, retention_days: int = 30, actor_user_id: int | None = None) -> dict[str, Any]:
        if not self.runtime_log_path:
            raise MaintenanceError("MAINTENANCE_LOG_PATH", "未配置运行日志路径")
        cutoff = self._now() - timedelta(days=max(1, retention_days))
        removed = self._remove_old_files(self.runtime_log_path.parent.glob(f"{self.runtime_log_path.name}.*"), cutoff)
        operation_id = self._record_operation(
            "logs", "completed", {"removed": removed, "retention_days": retention_days}, actor_user_id
        )
        return {"operation_id": operation_id, "removed": removed}

    def cleanup_temp(self, retention_days: int = 7, actor_user_id: int | None = None) -> dict[str, Any]:
        root = self.database.path.parent / "tmp"
        if not root.exists():
            return {
                "operation_id": self._record_operation("temp", "completed", {"removed": []}, actor_user_id),
                "removed": [],
            }
        cutoff = self._now() - timedelta(days=max(1, retention_days))
        removed = self._remove_old_files(root.iterdir(), cutoff)
        operation_id = self._record_operation(
            "temp", "completed", {"removed": removed, "retention_days": retention_days}, actor_user_id
        )
        return {"operation_id": operation_id, "removed": removed}

    def help_topics(self, query: str | None = None) -> list[dict[str, Any]]:
        with self.database.read() as connection:
            rows = connection.execute("SELECT * FROM help_topics WHERE enabled=1 ORDER BY section, slug").fetchall()
        result = []
        needle = (query or "").strip().lower()
        # A documented example code may appear in another article. Exact known
        # business codes must still resolve to their owning topic first.
        normalized = needle.upper().replace("-", "_")
        if "_" in normalized and re.fullmatch(r"[A-Z][A-Z0-9_]{2,119}", normalized):
            if any(normalized.startswith(prefixes) for prefixes, _ in self.ERROR_TOPIC_PREFIXES):
                return [self.help_topic_for_error(normalized)["topic"]]
        for row in rows:
            item = {
                "slug": row["slug"],
                "title": row["title"],
                "section": row["section"],
                "keywords": json.loads(row["keywords_json"]),
                "body": row["body"],
                "related_routes": json.loads(row["related_routes_json"]),
                "updated_at": row["updated_at"],
            }
            if not needle or any(needle in text.lower() for text in (
                item["title"], *item["keywords"], item["body"], item["section"], item["slug"], *item["related_routes"]
            )):
                result.append(item)
        if not result and needle and re.fullmatch(r"[a-z][a-z0-9_-]{2,119}", needle):
            return [self.help_topic_for_error(needle)["topic"]]
        order = {topic[0]: index for index, topic in enumerate(HELP_TOPICS)}
        def relevance(item: dict[str, Any]) -> tuple[int, int]:
            # A reference in the introduction should not outrank the article it names.
            title = item["title"].lower()
            if not needle or needle == title:
                rank = 0
            elif needle in title:
                rank = 1
            elif any(needle == word.lower() for word in item["keywords"]):
                rank = 2
            else:
                rank = 3
            return rank, order.get(item["slug"], len(order))

        result.sort(key=relevance)
        return result

    def help_topic(self, slug: str) -> dict[str, Any]:
        target = HELP_TOPIC_ALIASES.get(slug, slug)
        matches = [item for item in self.help_topics() if item["slug"] == target]
        if not matches:
            raise MaintenanceError("HELP_TOPIC_NOT_FOUND", "帮助主题不存在", 404, {"slug": slug})
        return {**matches[0], "slug": slug}

    def help_topic_for_error(self, code: str) -> dict[str, Any]:
        normalized = code.strip().upper().replace("-", "_")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,119}", normalized):
            raise MaintenanceError("HELP_ERROR_CODE_INVALID", "错误码格式无效", 422, {"code": code})
        slug = "errors"
        for prefixes, topic_slug in self.ERROR_TOPIC_PREFIXES:
            if normalized.startswith(prefixes):
                slug = topic_slug
                break
        return {"error_code": normalized, "topic": self.help_topic(slug)}
