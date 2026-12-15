"""Device profiles for capture options and immutable task references."""

import json
import sqlite3
from collections.abc import Sequence

from .values import DeviceError


def capture_ccds(profile: sqlite3.Row, allowed: list[int], requested: Sequence[int] | None) -> list[int]:
    """Retain the requested physical order. Only serial profiles constrain installed CCDs."""
    try:
        selected = [int(value) for value in (requested or allowed)]
    except (TypeError, ValueError) as exc:
        raise DeviceError("ccd_indices_invalid", "CCD 索引必须是整数") from exc
    if not selected or len(selected) != len(set(selected)) or not set(selected).issubset(allowed):
        raise DeviceError("ccd_indices_invalid", "CCD 选择必须是当前布局的唯一子集", details={"allowed": allowed})
    if profile["transport"] == "serial" and not set(selected).issubset(json.loads(profile["ccd_indices_json"])):
        raise DeviceError("ccd_profile_selection_invalid", "真实采集不能选择设备档案中未安装的CCD")
    return selected


class DeviceProfiles:
    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    def by_id(self, profile_id: int, *, enabled_only: bool = False) -> sqlite3.Row | None:
        # Old and stopped tasks keep access to their archived profile.
        enabled = " AND enabled=1" if enabled_only else ""
        return self._db.execute("SELECT * FROM device_profiles WHERE id=?" + enabled, (profile_id,)).fetchone()

    def enabled(self) -> list[sqlite3.Row]:
        return self._db.execute("SELECT * FROM device_profiles WHERE enabled=1 ORDER BY id").fetchall()

    def first_for_import(self) -> sqlite3.Row | None:
        """A WDT needs an archive reference, not an active connection."""
        return self._db.execute("SELECT id FROM device_profiles ORDER BY id LIMIT 1").fetchone()

    def dispersion_options(self) -> list[sqlite3.Row]:
        return self._db.execute(
            "SELECT id, name, transport, frame_count, ccds_per_frame, points_per_ccd, "
            "ccd_indices_json FROM device_profiles WHERE enabled=1 ORDER BY id"
        ).fetchall()
