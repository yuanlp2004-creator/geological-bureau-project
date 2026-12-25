"""只读源文件快照与指纹。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from ...serialization import json_sha256 as _sha256_json
from .errors import LegacyMigrationError
from .headers import file_family


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _source_snapshot(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
        if file_family(path) == "work":
            raise LegacyMigrationError("method_work_file", "新版方法文件请在方法管理中打开")
        raw = path.read_bytes()
    except OSError as exc:
        raise LegacyMigrationError(
            "legacy_source_unreadable", f"无法读取旧版源文件：{path}", details={"reason": str(exc)}
        ) from exc
    return {
        "path": str(path.resolve()),
        "name": path.name,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": _sha256_bytes(raw),
    }
