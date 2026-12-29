"""Publish complete exports and undo publication if their database transaction fails."""
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
import html
import logging
from pathlib import Path
import os
import re
import sqlite3
import tempfile
from uuid import uuid4

from .db import Database


_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_logger = logging.getLogger(__name__)


class ExportCommitUncertain(OSError):
    """The registration could not be verified, so keep both versions."""


@contextmanager
def export_transaction(
    database: Database, registered: Callable[[sqlite3.Connection], bool],
) -> Iterator[tuple[ExitStack, sqlite3.Connection]]:
    """Reserve the writer before publication. Undo only a failed registration."""
    with ExitStack() as files:
        ready_to_commit = False
        try:
            with database.write() as db:
                db.execute("BEGIN IMMEDIATE")
                yield files, db
                ready_to_commit = True
        except Exception:
            if not ready_to_commit:
                raise
            # A close error can be raised *after* a successful commit. A fresh
            # connection must see this operation's unique ID to confirm it.
            try:
                with database.read() as check:
                    committed = registered(check)
            except Exception as error:
                raise ExportCommitUncertain("无法核实导出登记，请先核对文件和导出记录") from error
            if not committed:
                raise
            _logger.warning("导出事务结束时报错，已通过独立连接确认提交", exc_info=True)


def xml_text(value: object) -> str:
    """Represent forbidden XML 1.0 code points visibly, without editing the source."""
    text = "" if value is None else str(value)
    return html.escape(_INVALID_XML.sub(lambda match: f"\\u{ord(match[0]):04X}", text), quote=True)


def publish_export(directory: Path, name: str, content: bytes, extension: str, strategy: str,
                   *, transaction: ExitStack | None = None) -> Path:
    publication = _publication(directory, name, content, extension, strategy)
    if transaction is not None:
        return transaction.enter_context(publication)
    with publication as path:
        return path


def _publish_new(temporary: Path, target: Path, extension: str, strategy: str) -> Path:
    index = 1
    while True:
        candidate = target if index == 1 else target.with_name(f'{target.stem} ({index}){extension}')
        try:
            # POSIX rename could replace a concurrent writer. On Windows even
            # removable media without hard links support exclusive rename.
            if os.name == 'nt':
                os.rename(temporary, candidate)
            else:
                os.link(temporary, candidate)
            return candidate
        except FileExistsError:
            if strategy != 'suffix':
                raise
            index += 1


def _replace_with_backup(temporary: Path, target: Path, backup: Path) -> None:
    if target.is_symlink() or not target.is_file():
        raise OSError("仅允许覆盖普通文件")
    if os.name == 'nt':
        # Preserve exactly the file displaced by the atomic replacement, even
        # when another process edited it just before the call.
        import ctypes
        from ctypes import wintypes

        replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        replace.argtypes = [wintypes.LPCWSTR] * 3 + [wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
        replace.restype = wintypes.BOOL
        if not replace(str(target), str(temporary), str(backup), 0, None, None):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(target, backup)
        _publish_new(temporary, target, "", "error")


def _restore_previous(target: Path, backup: Path | None, identity: os.stat_result, content: bytes) -> None:
    # Move the file first, then inspect that exact object. Never unlink or
    # replace a concurrent writer's file based on an earlier stat check.
    displaced = target.with_name(f".export-rollback-{uuid4().hex}.tmp")
    try:
        os.replace(target, displaced)
    except FileNotFoundError:
        pass
    else:
        if (displaced.is_symlink() or not os.path.samestat(identity, displaced.stat())
                or displaced.read_bytes() != content):
            try:
                _publish_new(displaced, target, "", "error")
                displaced.unlink(missing_ok=True)
            except OSError as error:
                raise OSError(f"并发修改的文件保留在 {displaced}") from error
            raise OSError("导出文件已被其他程序修改，已保留修改")
        displaced.unlink()
    if backup is not None:
        _publish_new(backup, target, "", "error")
        backup.unlink(missing_ok=True)


@contextmanager
def _publication(directory: Path, name: str, content: bytes, extension: str, strategy: str):
    if strategy not in {'suffix', 'error', 'overwrite'}:
        raise ValueError('invalid same-name strategy')
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    handle, filename = tempfile.mkstemp(prefix='.export-', suffix='.tmp', dir=directory)
    temporary = Path(filename)
    backup = None
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        identity = temporary.stat()
        if strategy == 'overwrite' and target.exists():
            previous = directory / f'.export-previous-{uuid4().hex}.tmp'
            try:
                _replace_with_backup(temporary, target, previous)
            except OSError as error:
                if previous.exists():
                    try:
                        _publish_new(previous, target, "", "error")
                        previous.unlink(missing_ok=True)
                    except OSError:
                        raise OSError(f"无法覆盖目标文件，原文件保留在 {previous}") from error
                raise
            backup = previous
        else:
            target = _publish_new(temporary, target, extension, strategy)
        try:
            yield target
        except ExportCommitUncertain as error:
            previous, backup = backup, None
            if previous is not None:
                raise ExportCommitUncertain(f"{error}，原文件保留在 {previous}") from error
            raise
        except BaseException:
            restore, backup = backup, None
            try:
                _restore_previous(target, restore, identity, content)
            except OSError as error:
                if restore is not None and restore.exists():
                    raise OSError(f"无法自动恢复导出文件，原文件保留在 {restore}。{error}") from error
                raise
            raise
    finally:
        for path in (temporary, backup):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    _logger.warning("无法清理导出临时文件 %s", path, exc_info=True)
