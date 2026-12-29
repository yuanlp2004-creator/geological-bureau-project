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
    # Display settings stay live. Only the parameters that identify and
    # configure the instrument are frozen with the first successful start.
    _capture_fields = (
        "name", "transport", "port", "baud_rate", "mirror", "frame_count", "ccds_per_frame",
        "points_per_ccd", "ccd_indices_json", "point_width_um", "protection_time_ms",
        "allow_ccd_drift_um", "enabled",
    )

    def __init__(self, connection: sqlite3.Connection):
        self._db = connection

    def by_id(self, profile_id: int, *, enabled_only: bool = False) -> sqlite3.Row | None:
        # Old and stopped tasks keep access to their archived profile.
        enabled = " AND enabled=1" if enabled_only else ""
        return self._db.execute("SELECT * FROM device_profiles WHERE id=?" + enabled, (profile_id,)).fetchone()

    def enabled(self) -> list[sqlite3.Row]:
        return self._db.execute("SELECT * FROM device_profiles WHERE enabled=1 ORDER BY id").fetchall()

    @classmethod
    def _capture_parameters(cls, profile) -> dict:
        params = {key: profile[key] for key in cls._capture_fields}
        params["ccd_indices_json"] = json.dumps(json.loads(params["ccd_indices_json"]), separators=(",", ":"))
        return params

    def snapshot_for_start(self, profile) -> dict:
        """Check the prepared adapter's inputs in the transaction that starts the task."""
        live = self.by_id(profile["id"], enabled_only=True)
        snapshot = self._capture_parameters(profile)
        if not live or self._capture_parameters(live) != snapshot:
            raise DeviceError("device_profile_changed", "设备档案已停用或参数已变化，请核对后重新开始", status_code=409)
        return snapshot

    def for_task(self, profile_id: int, condition: dict) -> sqlite3.Row | dict | None:
        live = self.by_id(profile_id)
        snapshot = condition.get("_capture_profile")
        if live is None or snapshot is None:
            return live  # Drafts and pre-snapshot records retain their original lookup.
        return dict(live) | {key: snapshot[key] for key in self._capture_fields}

    @staticmethod
    def task_summary(profile, task, *, captured: bool, include_mirror: bool = False) -> dict:
        summary = {key: profile[key] for key in (
            "id", "name", "transport", "screen_width_mm", "screen_resolution_px"
        )}
        if include_mirror:
            summary["mirror"] = bool(profile["mirror"])
        # Old tasks have no snapshot. Use only explicit evidence from their
        # recorded event for display, never to choose a device for a restart.
        if not captured and task["status"] in {"completed", "failed", "stopped"}:
            details = (task["last_event"] or {}).get("details") or {}
            if details.get("transport") in {"serial", "simulator"}:
                summary["transport"] = details["transport"]
            if include_mirror and isinstance(details.get("mirror"), bool):
                summary["mirror"] = details["mirror"]
        return summary

    def first_for_import(self) -> sqlite3.Row | None:
        """A WDT needs an archive reference, not an active connection."""
        return self._db.execute("SELECT id FROM device_profiles ORDER BY id LIMIT 1").fetchone()

    def dispersion_options(self) -> list[sqlite3.Row]:
        return self._db.execute(
            "SELECT id, name, transport, frame_count, ccds_per_frame, points_per_ccd, "
            "ccd_indices_json FROM device_profiles WHERE enabled=1 ORDER BY id"
        ).fetchall()
