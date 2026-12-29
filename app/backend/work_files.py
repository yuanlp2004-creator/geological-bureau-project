"""Local working files are snapshots. Publishing them never changes the source measurement."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import tempfile
from threading import Lock
from uuid import uuid4

from .audit import existing_actor_id, record_event
from .db import Database, utc_now
from .errors import DomainError
from .modules.legacy_migration import OPEN_RULES as LEGACY_OPEN_RULES, file_family
from .schemas.system import RuntimeEventCreate
from .services import AppService
from .work_storage import WORK_FOLDER, ensure_work_folder, _checked_stat


OPEN_RULES = {
    "methods": ("method", {"methods.write"}, {".mtd"}),
    "dispersion": ("dispersion", {"dispersion.read"}, {".wdt"}),
    "evaporation": ("evaporation", {"acquisition.read"}, {".edt"}),
    "edt-conversion": ("evaporation", {"postprocessing.write"}, {".edt"}),
    "analysis": ("sample", {"analysis.execute"}, {".cdt", ".cmt", ".gsamp"}),
    "spectra": ("sample", set(LEGACY_OPEN_RULES["spectra"][1:]), {".cdt", ".cmt", ".gsamp", ".edt", ".wdt"}),
    "full-time": ("sample", set(LEGACY_OPEN_RULES["full-time"][1:]), {".cmt", ".gsamp"}),
    "recalculate": ("intensity", {"postprocessing.read"}, {".pdt", ".gint", ".json"}),
    "intensity": ("intensity", {"analysis.read"}, {".pdt", ".gint", ".json"}),
    "reports": ("result", {"reports.read", "analysis.read"}, {".dat", ".gres"}),
}
_FORMATS = {
    "sample": ("样品", None), "intensity": ("强度", ".pdt"), "result": ("分析结果", ".dat"),
    "method": ("方法", ".mtd"), "dispersion": ("色散", ".wdt"), "evaporation": ("蒸发", ".edt"),
}
_FAILED = "work_files.failed."
_BATCH = "work_files.batch."
_log = logging.getLogger(__name__)


def _local(text: str) -> Path:
    raw = Path(text.strip())
    if not raw.is_absolute() or raw.drive.startswith("\\") or ".." in raw.parts or "\0" in text:
        raise DomainError("work_path_invalid", "请填写本机完整路径")
    if os.name == "nt" and any(
        part.endswith((" ", ".")) or Path(part).is_reserved()
        or any(c in '<>:"|?*' or ord(c) < 32 for c in part) for part in raw.parts[1:]
    ):
        raise DomainError("work_path_invalid", "路径含无效字符或保留名称")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(raw.anchor)) == 4:
            raise DomainError("work_path_invalid", "请选择本机文件夹")
    path = raw.resolve()
    if path == path.parent or path.drive.startswith("\\"):
        raise DomainError("work_path_invalid", "请选择本机磁盘下的独立文件夹")
    return path


def _put(db, key, value):
    db.execute("INSERT INTO app_settings(key, value_json, updated_at) VALUES (?,?,?) "
               "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
               (key, json.dumps(value, ensure_ascii=False), utc_now()))


def _safe_name(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "").strip(" .")[:120].rstrip(" .")


def _publish(directory: Path, stem: str, ext: str, writer, *, previous: Path | None = None) -> Path:
    # Only a validated sample batch may replace its own earlier snapshot.
    before = _checked_stat(previous) if previous else None
    fd, name = tempfile.mkstemp(dir=directory, prefix=".gs-", suffix=".tmp")
    os.close(fd)
    stage = Path(name)
    try:
        writer(stage)
        with stage.open("r+b") as file:
            os.fsync(file.fileno())
        if previous:
            after = _checked_stat(previous)
            if (not os.path.samestat(before, after) or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns):
                raise DomainError("sample_work_file_changed", "样品文件在保存期间发生变化，请核对后重新保存")
            stage.replace(previous)
            return previous
        for index in range(1, 10001):
            target = directory / (stem + (f" ({index})" if index > 1 else "") + ext)
            try:
                if os.name == "nt":
                    stage.rename(target)
                else:
                    os.link(stage, target)
                return target
            except FileExistsError:
                continue
        raise OSError("too many work files with the same name")
    finally:
        stage.unlink(missing_ok=True)


class WorkFiles:
    def __init__(self, database: Database, service: AppService):
        self.database = database
        self.service = service
        self.default = database.path.parent.resolve() / WORK_FOLDER
        self._lock = Lock()

    @staticmethod
    def _discarded(db, kind, source_id):
        if kind in {"sample", "evaporation"}:
            from .modules.acquisition import capture_file_discarded
            return capture_file_discarded(db, kind, source_id)
        if kind == "dispersion":
            from .modules.dispersion import dispersion_file_discarded
            return dispersion_file_discarded(db, source_id)
        return False

    def _pending(self, *, retry=False):
        with (self.database.write() if retry else self.database.read()) as db:
            if retry:
                db.execute("BEGIN IMMEDIATE")
            pending = []
            rows = db.execute("SELECT key, value_json FROM app_settings WHERE key GLOB ? ORDER BY updated_at DESC",
                              (_FAILED + "*",)).fetchall()
            for row in rows:
                item = json.loads(row["value_json"])
                if not self._discarded(db, item["kind"], item["source_id"]):
                    pending.append(item)
                elif retry:
                    db.execute("DELETE FROM app_settings WHERE key=?", (row["key"],))
            return pending

    def status(self) -> dict:
        pending = self._pending()
        error = pending[0]["message"] if pending else None
        try:
            ensure_work_folder(self.default)
        except (OSError, ValueError):
            error = "样品文件夹不可用，请检查数据盘和文件夹权限"
        return {"directory": str(self.default), "default_directory": str(self.default),
                "failed_count": len(pending), "last_error": error}

    def save(self, kind: str, source_id: int, actor: int | None, name: str | None = None) -> None:
        # This callback runs after the owning transaction. Do not retry a physical capture on disk failure.
        try:
            with self._lock:
                self._save(kind, source_id, actor, name)
        except Exception:
            _log.exception("Unable to record work file operation %s #%s", kind, source_id)

    def replacement_details(self, task, method):
        from .modules.acquisition import sample_target

        target = sample_target(task)
        if (not target or task["method_id"] != method["id"] or task["method_version"] != method["version"]
                or task["status"] not in {"draft", "completed", "failed", "stopped", "between_repeats"}):
            return {}
        group, ext = target
        with self.database.read() as db:
            row = db.execute("SELECT value_json FROM app_settings WHERE key=?", (_BATCH + group,)).fetchone()
        binding = json.loads(row[0]) if row else {}
        filename = task["name"] + ext
        if binding.get("filename") != filename or not (self.default / filename).is_file():
            return {}
        return {"replace_filename": filename, "replace_manifest_sha256": binding["manifest_sha256"]}

    def begin_sample(self, create_task, actor, *, previous_task=None, replace_hash=None):
        """Publish the empty file and bind its name before allowing a first shot."""
        from .modules.acquisition import AcquisitionError, sample_target, start_sample_archive

        previous = backup = path = None
        with self._lock:
            try:
                ensure_work_folder(self.default)
                with self.database.write() as db:
                    task = create_task(db)
                    group, ext = sample_target(task)
                    stem = task["name"]
                    if Path(stem + ext).is_reserved() or Path(stem).name != stem:
                        raise AcquisitionError("sample_work_file_name", "该编号不能用作样品文件名，请换一个编号")
                    binding = {}
                    if replace_hash:
                        old = sample_target(previous_task) if previous_task else None
                        row = db.execute("SELECT value_json FROM app_settings WHERE key=?",
                                         (_BATCH + old[0],)).fetchone() if old else None
                        current = json.loads(row[0]) if row else {}
                        if (current.get("manifest_sha256") != replace_hash
                                or Path(current["filename"]) != Path(stem + ext)
                                or previous_task["name"].casefold() != stem.casefold()
                                or previous_task["method_version_id"] != task["method_version_id"]):
                            raise AcquisitionError("sample_work_file_changed", "原批次已变化，请重新确认", status_code=409)
                        previous = self.default / current["filename"]
                        _checked_stat(previous)
                        backup = self.default / f".gs-{uuid4().hex}.tmp"
                        os.link(previous, backup)
                        # A later resumption of the older task must never append to the new batch.
                        _put(db, _BATCH + old[0], {"replaced": True})

                    def write(stage):
                        binding["manifest_sha256"] = start_sample_archive(stage, group, previous, replace_hash)

                    path = _publish(self.default, stem, ext, write, previous=previous)
                    binding["filename"] = path.name
                    _put(db, _BATCH + group, binding)
                    record_event(db, actor, "work_file.create", "sample", task["id"],
                                 {"path": str(path), "replaced": previous is not None})
                return task
            except Exception as exc:
                if path:
                    if backup:
                        backup.replace(path)
                    else:
                        path.unlink(missing_ok=True)
                if isinstance(exc, (OSError, ValueError)) and not isinstance(exc, DomainError):
                    raise AcquisitionError("sample_work_file_create", "无法创建样品文件，请检查文件夹、磁盘空间和权限") from exc
                raise
            finally:
                if backup:
                    backup.unlink(missing_ok=True)

    def _sample_batch(self, source_id):
        from .modules.acquisition import SampleQueries, write_sample_batch

        with self.database.read() as db:
            db.execute("BEGIN")
            members = SampleQueries(db).work_file_members(source_id)
            if not members:
                raise DomainError("sample_work_file_unavailable", "当前库没有对应的完整样品")
            first = members[0]
            group = first["file_group"]
            key = _BATCH + group
            ext = ".cmt" if first["storage_mode"] == "full_interval" else ".cdt"
            stem = _safe_name(first["task_name"]) if group.startswith("session:") else ""
            if not stem or Path(stem + ext).is_reserved():
                label = _safe_name(first["sample_name_original"])
                stem = f"样品-{first['id']:06d}" + (f"-{label}" if label else "")
            row = db.execute("SELECT value_json FROM app_settings WHERE key=?", (key,)).fetchone()
            binding = json.loads(row[0]) if row else {}
            filename = binding.get("filename")
            if not row:
                # Continue the first auto-saved v1 measurement after an upgrade.
                # Never adopt a file based on the sample name alone.
                old = db.execute(
                    "SELECT json_extract(details_json,'$.path') FROM audit_events WHERE action='work_file.save' "
                    "AND target_type='sample' AND target_id=? ORDER BY id DESC LIMIT 1", (first["id"],)
                ).fetchone()
                if old and old[0] and Path(old[0]).suffix.lower() == ext:
                    filename = Path(old[0]).name
            previous = None
            if filename:
                target = self.default / filename
                if target.parent != self.default or target.suffix.lower() != ext or target.name != filename:
                    raise DomainError("sample_work_file_path", "原样品文件路径无效")
                if target.exists():
                    previous = target
                else:
                    stem = target.stem

            def write(stage):
                binding["manifest_sha256"] = write_sample_batch(
                    self.database, db, members, stage, previous, binding.get("manifest_sha256"))

            path = _publish(self.default, stem, ext, write, previous=previous)
            binding["filename"] = path.name
            return path, key, binding, [row["id"] for row in members]

    def _save(self, kind, source_id, actor, name):
        label, ext = _FORMATS[kind]
        safe_name = _safe_name(name)[:64]
        stem = f"{label}-{source_id:06d}" + (f"-{safe_name}" if safe_name else "")
        key = f"{_FAILED}{kind}.{source_id}"
        try:
            directory = self.default
            ensure_work_folder(directory)
            if kind == "sample":
                path, batch_key, binding, sample_ids = self._sample_batch(source_id)
            elif kind == "dispersion":
                from .modules.dispersion import write_dispersion
                path = _publish(directory, stem, ext, lambda p: write_dispersion(self.database, source_id, p))
            elif kind == "evaporation":
                from .modules.acquisition import write_evaporation
                path = _publish(directory, stem, ext, lambda p: write_evaporation(self.database, source_id, p))
            else:
                from .modules.analysis import write_analysis
                path = _publish(directory, stem, ext, lambda p: write_analysis(self.database, source_id, kind, p))
        except Exception as exc:
            _log.warning("Cannot save %s #%s", kind, source_id, exc_info=True)
            reason = exc.message if isinstance(exc, DomainError) else "请检查样品文件夹权限和磁盘空间"
            message = f"{label} #{source_id} 已入库，文件未保存。{reason}。可在软件设置中重新保存。"
            details = {"kind": kind, "source_id": source_id, "name": name, "message": message}
            with self.database.write() as db:
                db.execute("BEGIN IMMEDIATE")
                if self._discarded(db, kind, source_id):
                    db.execute("DELETE FROM app_settings WHERE key=?", (key,))
                    return
                _put(db, key, details)
                record_event(db, existing_actor_id(db, actor), "work_file.failed", kind, source_id, details)
            severity = "error"
        else:
            with self.database.write() as db:
                details = {"path": str(path)}
                if kind == "sample":
                    _put(db, batch_key, binding)
                    db.execute("DELETE FROM app_settings WHERE key IN (SELECT ? || value FROM json_each(?))",
                               (_FAILED + "sample.", json.dumps(sample_ids)))
                    details["record_count"] = len(sample_ids)
                else:
                    db.execute("DELETE FROM app_settings WHERE key=?", (key,))
                record_event(db, existing_actor_id(db, actor), "work_file.save", kind, source_id, details)
            message = f"已保存{label}文件　{path.name}"
            severity = "info"
        self.service.append_event(RuntimeEventCreate(category="export", severity=severity, message=message[:500]))
        return sample_ids if kind == "sample" and severity == "info" else ()

    def retry(self, actor: int) -> dict:
        with self._lock:
            saved = set()
            for item in self._pending(retry=True):
                if item["kind"] != "sample" or item["source_id"] not in saved:
                    saved.update(self._save(item["kind"], item["source_id"], actor, item["name"]) or ())
        return self.status()

    def open(self, text: str, purpose: str, actor: int, permissions) -> dict:
        kind, required, extensions = OPEN_RULES[purpose]
        legacy_extensions, *legacy_required = LEGACY_OPEN_RULES[purpose]
        can_open = required.issubset(permissions)
        can_import = set(legacy_required).issubset(permissions)
        if not can_open and not can_import:
            raise DomainError("work_file_denied", "没有打开该文件的权限", status_code=403)
        path = _local(text)
        if path.suffix.lower() not in extensions:
            raise DomainError("work_file_type", f"请选择{_FORMATS[kind][0]}文件（{' / '.join(sorted(extensions))}）")
        shared = path.suffix.lower() in legacy_extensions
        if not shared and not can_open:
            raise DomainError("work_file_denied", "没有打开新版工作文件的权限", status_code=403)
        if not path.is_file():
            raise DomainError("work_file_missing", "工作文件不存在或无法读取", status_code=404)
        if shared and file_family(path) == "legacy":
            if not can_import:
                raise DomainError("legacy_file_denied", "没有导入该旧版文件的权限", status_code=403)
            # The existing migration endpoint checks permissions again and streams CMT previews.
            return {"legacy": True}
        if not can_open:
            raise DomainError("work_file_denied", "没有打开新版工作文件的权限", status_code=403)
        if purpose == "spectra":
            kind = {".wdt": "dispersion", ".edt": "evaporation"}.get(path.suffix.lower(), kind)
        if kind == "method":
            from .modules.dispersion import DispersionService
            from .modules.methods import open_method_file
            return open_method_file(self.database, path, actor,
                                    archived_calibrations=DispersionService.archived_calibration_ids)
        if kind == "sample":
            from .modules.acquisition import open_sample
            result = open_sample(self.database, path, actor, full_time_only=purpose == "full-time")
            source_id = result["sample_ids"][0]
        elif kind == "dispersion":
            from .modules.dispersion import open_dispersion
            result = open_dispersion(self.database, path, actor)
            source_id = result["task_id"]
        elif kind == "evaporation":
            from .modules.acquisition import open_evaporation
            result = open_evaporation(self.database, path, actor)
            source_id = result["task_id"]
        else:
            from .modules.analysis import open_analysis
            result = open_analysis(self.database, path, kind, actor)
            source_id = result["run_id"]
        details = {"path": str(path), "purpose": purpose}
        if kind == "sample" and "file_group" in result:
            details.update(file_group=result["file_group"], sample_ids=result["sample_ids"], task_ids=result["task_ids"])
        with self.database.write() as db:
            record_event(db, actor, "work_file.open", kind, source_id, details)
        return result
