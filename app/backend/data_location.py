"""A permanent launcher directory selects the data folder before SQLite opens."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .db import Database, utc_now
from .upgrade import UpgradeError, copy_verified_database
from .work_storage import LEGACY_DIRECTORY, WORK_FOLDER, copy_work_files, inventory, previous_directory

_STATE = "data-location.json"
_DATABASE = "geospectrum.sqlite3"


def _read(root: Path) -> dict:
    try:
        raw = (root / _STATE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"current": str(root.resolve())}
    state = json.loads(raw)
    if not isinstance(state, dict) or not isinstance(state.get("current"), str) or not Path(state["current"]).is_absolute():
        raise ValueError("数据目录配置损坏，请检查原启动目录")
    return state


def _write(root: Path, state: dict) -> None:
    fd, name = tempfile.mkstemp(dir=root, prefix=".data-location-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, root / _STATE)
    finally:
        Path(name).unlink(missing_ok=True)


def _target(text: str, current: Path, root: Path) -> Path:
    raw = Path(text.strip())
    if not raw.is_absolute() or raw.drive.startswith("\\") or ".." in raw.parts:
        raise ValueError("请填写本机文件夹的完整路径")
    if os.name == "nt" and any(
        part.endswith((" ", ".")) or Path(part).is_reserved()
        or any(c in '<>:"|?*' or ord(c) < 32 for c in part) for part in raw.parts[1:]
    ):
        raise ValueError("文件夹名称含无效字符或保留名称")
    target = raw.resolve()
    if target == current:
        return current
    if target == target.parent or target.drive.startswith("\\"):
        raise ValueError("请选择本机磁盘下的独立文件夹")
    if any(target.is_relative_to(base) or base.is_relative_to(target) for base in (root.resolve(), current)):
        raise ValueError("请选择与现有数据目录相互独立的文件夹")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("请使用新文件夹或空文件夹，已有文件不会被覆盖")
    parent = next((p for p in (target, *target.parents) if p.exists()), None)
    if not parent or not parent.is_dir():
        raise ValueError("找不到磁盘或上级文件夹")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(parent.anchor)) == 4:
            raise ValueError("请使用本机磁盘，不能使用网络驱动器")
    with tempfile.TemporaryFile(dir=parent):
        pass
    return target


def _work_plan(db: sqlite3.Connection, current: Path, target: Path):
    previous = previous_directory(db)
    if previous and (target.is_relative_to(previous) or previous.is_relative_to(target)):
        raise ValueError("请选择与原样品文件夹相互独立的位置")
    files = inventory(current, previous)
    wal = current / (_DATABASE + "-wal")
    try:
        wal_bytes = wal.stat().st_size
    except FileNotFoundError:
        wal_bytes = 0
    parent = next((p for p in (target, *target.parents) if p.exists()), None)
    if parent is None:
        raise ValueError("找不到目标磁盘")
    required = (current / _DATABASE).stat().st_size + wal_bytes + sum(size for _, size, _ in files.values())
    if shutil.disk_usage(parent).free < required:
        raise ValueError("目标磁盘可用空间不足，无法同时保存数据库和样品工作文件")
    return previous, files


def location(database: Database) -> dict:
    state = _read(database.installation_dir)
    if Path(state["current"]) != database.path.parent.resolve():
        raise ValueError("当前数据目录已变化，请重新启动软件")
    return state


def schedule(database: Database, directory: str, actor: int) -> dict:
    root = database.installation_dir
    current = database.path.parent.resolve()
    target = _target(directory, current, root)
    state: dict = {"current": str(current)}
    if target != current:
        with database.read() as db:
            _, files = _work_plan(db, current, target)
        if any(path.is_relative_to(current / WORK_FOLDER) for path in files):
            state["work_folder_required"] = True
        state["pending"] = str(target)
    with database.write() as db:
        before = location(database)
        if before == state:
            return state
        details = {"changed_groups": ["data_location"], "before": before, "after": state}
        db.execute("INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
                   "VALUES (?, 'settings.update', 'settings', NULL, ?, ?)",
                   (actor, json.dumps(details, ensure_ascii=False), utc_now()))
        _write(root, state)
    return state


def _migrate(root: Path, current: Path, target: Path) -> None:
    """Publish only after verifying the copy. The startup pointer changes last."""
    source = current / _DATABASE
    with closing(sqlite3.connect(source.as_uri() + "?mode=rw", uri=True)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        state = _read(root)
        if state["current"] != str(current) or state.get("pending") != str(target):
            raise UpgradeError("保存位置已更改，请重新启动软件")
        previous, files = _work_plan(guard, current, target)
        if state.get("work_folder_required") and not any(path.is_relative_to(current / WORK_FOLDER) for path in files):
            raise ValueError("原样品文件夹已移走或清空，请检查样品工作文件")
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".geospectrum-", dir=target) as stage:
            replica = Path(stage) / _DATABASE
            copy_verified_database(source, replica)
            if previous is not None:
                # Retire the separate setting on the verified copy only.
                with closing(sqlite3.connect(replica)) as db:
                    db.execute("DELETE FROM app_settings WHERE key=?", (LEGACY_DIRECTORY,))
                    db.commit()
                    if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                        raise UpgradeError("无法保存新位置设置")
            work = Path(stage) / WORK_FOLDER
            copy_work_files(current, previous, work, files)
            if any(path != Path(stage) for path in target.iterdir()):
                raise ValueError("目标文件夹已被占用，请选择空文件夹")
            # Publish both verified items before changing the startup pointer.
            # Roll back only items we published, never a pre-existing destination.
            published = []
            try:
                for item in (replica, work):
                    final = target / item.name
                    if os.name != "nt" and item == replica:
                        os.link(item, final)
                        item.unlink()
                    else:
                        item.rename(final)
                    published.append((final, item))
                _write(root, {"current": str(target)})
            except (OSError, ValueError, RuntimeError):
                for final, item in reversed(published):
                    final.rename(item)
                raise


def startup_directory(root: Path, *, apply_pending: bool = True) -> Path:
    state = _read(root)
    current = Path(state["current"])
    database = current / _DATABASE
    if (root / _STATE).exists() and (not database.is_file() or database.stat().st_size == 0):
        # Never silently initialize an empty profile or resume an obsolete database.
        raise UpgradeError(f"找不到已选数据库，请检查数据盘：{current}")
    if not apply_pending or not state.get("pending"):
        return current
    try:
        target = _target(state["pending"], current, root)
        if target != current:
            _migrate(root, current, target)
        return target
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        if _read(root) != state:
            raise UpgradeError("保存位置已更改，请重新启动软件") from exc
        message = str(exc) if isinstance(exc, ValueError) else "请检查目录权限、磁盘空间和数据库完整性"
        _write(root, {"current": str(current), "error": f"切换失败，已保留原数据目录。{message}"})
        return current
