"""Local working files are snapshots. Publishing them never changes the source measurement."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import tempfile
from threading import Lock

from .audit import existing_actor_id, record_event
from .db import Database, utc_now
from .errors import DomainError
from .modules.legacy_migration import OPEN_RULES as LEGACY_OPEN_RULES, file_family
from .schemas.system import RuntimeEventCreate
from .services import AppService
from .work_storage import WORK_FOLDER, ensure_work_folder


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


def _publish(directory: Path, stem: str, ext: str | None, writer) -> Path:
    # Never replace an existing file, including one created after the dialog closed.
    fd, name = tempfile.mkstemp(dir=directory, prefix=".gs-", suffix=".tmp")
    os.close(fd)
    stage = Path(name)
    try:
        # Samples derive the extension from the same snapshot as the written bands.
        written_ext = writer(stage)
        if ext is None:
            ext = written_ext
        with stage.open("r+b") as file:
            os.fsync(file.fileno())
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

    def _save(self, kind, source_id, actor, name):
        label, ext = _FORMATS[kind]
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "").strip(" .")[:64]
        stem = f"{label}-{source_id:06d}" + (f"-{safe_name}" if safe_name else "")
        key = f"{_FAILED}{kind}.{source_id}"
        try:
            directory = self.default
            ensure_work_folder(directory)
            if kind == "sample":
                from .modules.acquisition import write_sample
                path = _publish(directory, stem, ext, lambda p: write_sample(self.database, source_id, p))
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
                db.execute("DELETE FROM app_settings WHERE key=?", (key,))
                record_event(db, existing_actor_id(db, actor), "work_file.save", kind, source_id, {"path": str(path)})
            message = f"已保存{label}文件　{path.name}"
            severity = "info"
        self.service.append_event(RuntimeEventCreate(category="export", severity=severity, message=message[:500]))

    def retry(self, actor: int) -> dict:
        with self._lock:
            for item in self._pending(retry=True):
                self._save(item["kind"], item["source_id"], actor, item["name"])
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
        with self.database.write() as db:
            record_event(db, actor, "work_file.open", kind, source_id, {"path": str(path), "purpose": purpose})
        return result
