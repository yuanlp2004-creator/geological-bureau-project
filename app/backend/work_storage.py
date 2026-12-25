"""The database and its sample files share one data location."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat

WORK_FOLDER = "样品工作文件"
LEGACY_DIRECTORY = "work_files.directory"
_SUFFIXES = {".cdt", ".cmt", ".wdt", ".edt", ".pdt", ".dat", ".gsamp", ".gint", ".gres"}


def _checked_stat(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"样品文件夹中有链接，请检查原件后再试：{path}")
    return info


def ensure_work_folder(folder: Path) -> None:
    folder.mkdir(exist_ok=True)
    if not stat.S_ISDIR(_checked_stat(folder).st_mode):
        raise ValueError("样品文件夹不可用，请检查数据保存位置")


def previous_directory(db: sqlite3.Connection) -> Path | None:
    row = db.execute("SELECT value_json FROM app_settings WHERE key=?", (LEGACY_DIRECTORY,)).fetchone()
    if row is None:
        return None
    value = json.loads(row[0])
    if not isinstance(value, str):
        raise ValueError("原样品文件夹设置无效")
    folder = Path(value)
    if not folder.is_absolute() or folder.drive.startswith("\\") or folder == folder.parent or ".." in folder.parts:
        raise ValueError("原样品文件夹设置无效")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(folder.anchor)) == 4:
            raise ValueError("原样品文件夹必须位于本机磁盘")
    return folder


def _previous_work_file(path: Path) -> bool:
    if path.suffix.lower() in _SUFFIXES:
        return True
    if path.suffix.lower() == ".json":
        with path.open("rb") as stream:
            return b'"geospectrum-intensity-v1"' in stream.read(1024)
    return False


def inventory(current: Path, previous: Path | None) -> dict[Path, tuple[Path, int, int]]:
    """Include organized subfolders in the dedicated tree. The old picker could
    point at a general-purpose directory, so only collect work files written there.
    """
    folder = current / WORK_FOLDER
    files = {}

    def collect(base: Path, *, external: bool = False) -> None:
        if not stat.S_ISDIR(_checked_stat(base).st_mode):
            raise ValueError(f"无法读取样品文件夹：{base}")
        for path in base.iterdir():
            if external and path.suffix.lower() not in _SUFFIXES | {".json"}:
                continue
            info = _checked_stat(path)
            if stat.S_ISDIR(info.st_mode):
                if not external:
                    collect(path)
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"无法迁移特殊文件：{path}")
            if path.match(".gs-*.tmp") or (external and not _previous_work_file(path)):
                continue
            relative = Path(path.name) if external else path.relative_to(folder)
            files[path] = (relative, info.st_size, info.st_mtime_ns)

    try:
        folder.lstat()
    except FileNotFoundError:
        pass  # No files have been generated on a fresh profile.
    else:
        collect(folder)
    if previous is not None and not previous.is_relative_to(folder):
        try:
            collect(previous, external=True)
        except OSError as exc:
            raise ValueError(f"无法读取原样品文件夹，请检查磁盘和权限：{previous}") from exc
    return files


def copy_work_files(current: Path, previous: Path | None, destination: Path,
                    files: dict[Path, tuple[Path, int, int]]) -> None:
    destination.mkdir()
    for source, (relative, size, _) in files.items():
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # Files from a former custom location can share a name with a default file.
        index = 1
        while target.exists():
            index += 1
            target = destination / relative.with_stem(f"{relative.stem} ({index})")
        _checked_stat(source)
        shutil.copy2(source, target)
        with source.open("rb") as original, target.open("rb") as replica:
            if (target.stat().st_size != size or
                    hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(replica, "sha256").digest()):
                raise ValueError(f"样品工作文件校验失败：{relative}")
    if files != inventory(current, previous):
        raise ValueError("迁移期间样品工作文件发生变化，请重新选择保存位置")
