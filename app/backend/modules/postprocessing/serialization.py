"""稳定 JSON 与内容哈希。"""

from __future__ import annotations

import hashlib
from typing import Any

from ...serialization import json_sha256, stable_json as _json


def _sha(value: Any) -> str:
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    return json_sha256(value)
