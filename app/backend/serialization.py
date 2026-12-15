"""Byte-stable encoding for persisted snapshots shared across modules."""

import hashlib
import json


def stable_json(value: object) -> str:
    """Preserve the sorted compact UTF-8 representation used by existing hashes."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def json_sha256(value: object) -> str:
    return hashlib.sha256(stable_json(value).encode("utf-8")).hexdigest()
