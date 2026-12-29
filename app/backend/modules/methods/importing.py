"""Import validated snapshots in the transaction that also stores source evidence."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

from ...serialization import stable_json
from .catalog import OpticalCatalog
from .errors import MethodDomainError
from .legacy_values import restore_imported_exposure
from .values import method_name_key

if TYPE_CHECKING:
    from .service import MethodService


@dataclass(frozen=True)
class ImportedMethod:
    method_id: int
    name: str
    payload: dict[str, Any]


class MethodImport:
    """Writes only to the caller's connection. A failed import rolls back as one unit."""

    def __init__(self, connection: sqlite3.Connection, methods: MethodService, fingerprint: str, now: str):
        self._db = connection
        self._methods = methods
        self._catalog = OpticalCatalog(connection)
        self._suffix = f" · 旧版 {fingerprint[:6]}"
        self._now = now
        self._names = {method_name_key(row[0]) for row in connection.execute("SELECT name FROM methods")}

    def _target_name(self, desired: str, exists: str) -> str:
        return desired + self._suffix if self._db.execute(exists, (desired,)).fetchone() else desired

    def layout(self, desired: str, geometry: dict[str, Any]) -> tuple[int, str]:
        name = self._target_name(desired, "SELECT 1 FROM ccd_layouts WHERE name=? COLLATE NOCASE")
        return self._catalog.add_layout(name, geometry, self._now, allow_drift_um=0.0), name

    def calibration(self, desired: str, layout_id: int, coefficients: list[float]) -> tuple[int, str]:
        name = self._target_name(desired, "SELECT 1 FROM dispersion_calibrations WHERE name=? COLLATE NOCASE")
        return self._catalog.add_calibration(name, layout_id, stable_json(coefficients), self._now), name

    def publish(
        self, desired: str, description: str, payload: dict[str, Any], actor_user_id: int
    ) -> ImportedMethod:
        name = desired
        copy_index = 1
        while method_name_key(name) in self._names:
            name = desired + self._suffix + (f"-{copy_index}" if copy_index > 1 else "")
            copy_index += 1
        restore_imported_exposure(payload)
        canonical, errors = self._methods._validate_payload(payload, self._db)
        if errors:
            raise MethodDomainError("legacy_normalized_method_invalid", f"旧方法“{desired}”转换后未通过当前规则校验",
                                    details={"validation_errors": errors})
        cursor = self._db.execute(
            "INSERT INTO methods(name, description, work_type, status, current_version, "
            "created_at, updated_at) VALUES (?, ?, 'spectral', 'active', 1, ?, ?)",
            (name, description, self._now, self._now),
        )
        method_id = int(cursor.lastrowid)
        self._db.execute(
            "INSERT INTO method_versions(method_id, version, state, payload_json, validation_errors_json, "
            "created_at, created_by) VALUES (?, 1, 'published', ?, '[]', ?, ?)",
            (method_id, stable_json(canonical), self._now, actor_user_id),
        )
        self._names.add(method_name_key(name))
        return ImportedMethod(method_id, name, canonical)
