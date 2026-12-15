"""只读源文件快照与指纹。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from ...serialization import json_sha256 as _sha256_json
from .errors import LegacyMigrationError


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _source_snapshot(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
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
