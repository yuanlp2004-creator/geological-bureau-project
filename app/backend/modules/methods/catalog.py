"""Stable, transaction-bound access to optical layouts and calibration coefficients.

New calibrations and corrected CCD gaps always create new records. A historical
capture can still resolve its original geometry even after the active method changes.
"""

import json
import sqlite3
from typing import Any

from ...serialization import stable_json
from .errors import MethodDomainError


class OpticalCatalog:
    # Public two-column projection for paginated compound spectrum indexes. Avoid
    # fetching the entire index or doing a separate layout lookup for each result.
    LAYOUT_SIZES_SQL = "SELECT id, points_per_ccd FROM ccd_layouts"

    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    @staticmethod
    def indices(layout: sqlite3.Row | dict[str, Any]) -> list[int]:
        return [int(value) for value in json.loads(layout["ccd_indices_json"] or "[]")]

    def layout(self, reference: int | str) -> sqlite3.Row | None:
        if isinstance(reference, int) or (isinstance(reference, str) and reference.isdigit()):
            return self._db.execute("SELECT * FROM ccd_layouts WHERE id=?", (int(reference),)).fetchone()
        return self._db.execute("SELECT * FROM ccd_layouts WHERE name=?", (str(reference),)).fetchone()

    def capture_layout(self, reference: int | str) -> sqlite3.Row | None:
        """Old capture task requests may contain a numeric layout name."""
        return self._db.execute(
            "SELECT * FROM ccd_layouts WHERE id=? OR name=?",
            (reference if str(reference).isdigit() else -1, str(reference)),
        ).fetchone()

    def layouts(self) -> list[sqlite3.Row]:
        return self._db.execute("SELECT * FROM ccd_layouts ORDER BY id").fetchall()

    def points_per_ccd(self, layout_id: int) -> int:
        row = self._db.execute("SELECT points_per_ccd FROM ccd_layouts WHERE id=?", (layout_id,)).fetchone()
        if row is None:
            raise MethodDomainError("method_geometry_missing", "采集引用的 CCD 布局不存在")
        return int(row[0])

    def calibration(self, reference: int | str) -> sqlite3.Row | None:
        if isinstance(reference, int) or (isinstance(reference, str) and reference.isdigit()):
            return self._db.execute(
                "SELECT * FROM dispersion_calibrations WHERE id=? AND enabled=1", (int(reference),)
            ).fetchone()
        return self._db.execute(
            "SELECT * FROM dispersion_calibrations WHERE name=? AND enabled=1", (str(reference),)
        ).fetchone()

    def reference_coefficients(self, layout_id: int) -> list[float]:
        row = self._db.execute(
            "SELECT coefficients_json FROM dispersion_calibrations WHERE ccd_layout_id=? AND enabled=1 ORDER BY id LIMIT 1",
            (layout_id,),
        ).fetchone()
        return json.loads(row[0]) if row else []

    def has_calibration_name(self, name: str) -> bool:
        return self._db.execute("SELECT 1 FROM dispersion_calibrations WHERE name=?", (name,)).fetchone() is not None

    def available_calibration_name(self, base_name: str, version: int) -> str:
        """A user-supplied name may already use the generated version suffix."""
        candidate = base_name
        index = 1
        while self.has_calibration_name(candidate):
            suffix = f" · v{version}" + (f" ({index})" if index > 1 else "")
            candidate = base_name[:120 - len(suffix)] + suffix
            index += 1
        return candidate

    def add_layout(
        self, name: str, geometry: dict[str, Any], now: str, *, allow_drift_um: float = 300.0
    ) -> int:
        # WDT uses the baseline default tolerance; MTD import explicitly passes zero.
        cursor = self._db.execute(
            "INSERT INTO ccd_layouts(name,frame_count,ccds_per_frame,points_per_ccd,point_width,"
            "gap_points_json,ccd_indices_json,allow_drift_um,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (name, geometry["frame_count"], geometry["ccds_per_frame"], geometry["points_per_ccd"],
             geometry["point_width"], stable_json(geometry["gap_points"]), stable_json(geometry["ccd_indices"]),
             allow_drift_um, now),
        )
        return int(cursor.lastrowid)

    def layout_with_gaps(self, original_id: int, name: str, gaps: list[float], now: str) -> int:
        cursor = self._db.execute(
            "INSERT INTO ccd_layouts(name,frame_count,ccds_per_frame,points_per_ccd,point_width,gap_points_json,"
            "ccd_indices_json,wavelength_min,wavelength_max,allow_drift_um,created_at) "
            "SELECT ?,frame_count,ccds_per_frame,points_per_ccd,point_width,?,ccd_indices_json,"
            "wavelength_min,wavelength_max,allow_drift_um,? FROM ccd_layouts WHERE id=?",
            (name, stable_json(gaps), now, original_id),
        )
        if not cursor.rowcount:
            raise MethodDomainError("method_geometry_missing", "待修正的 CCD 布局不存在")
        return int(cursor.lastrowid)

    def add_calibration(
        self, name: str, layout_id: int, coefficients_json: str, now: str, *,
        wavelength_min: float = 160, wavelength_max: float = 800
    ) -> int:
        cursor = self._db.execute(
            "INSERT INTO dispersion_calibrations(name,ccd_layout_id,wavelength_min,wavelength_max,"
            "coefficients_json,enabled,created_at) VALUES (?,?,?,?,?,1,?)",
            (name, layout_id, wavelength_min, wavelength_max, coefficients_json, now),
        )
        return int(cursor.lastrowid)
