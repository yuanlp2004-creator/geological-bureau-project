from __future__ import annotations

import json
import random
from sqlite3 import Row

from ..devices import DeviceEvent, MethodSignal, ReplayRequest, simulate_signal
from ..methods import MethodDomainError, MethodService
from ..spectral_lines import standard_point_name


def _emission_rate(line, name, kind):
    """A forward model only. Never read saved intensities, curve fits or measured results."""
    if line["line_type"] != "analysis":
        return {"baseline": 2200.0, "positioning": 1700.0, "internal_standard": 1250.0}[line["line_type"]]
    if kind == "blank":
        return 5.0
    standards = {standard_point_name(point, i).casefold(): float(point["value"])
                 for i, point in enumerate(line.get("standard_points", []))}
    # Each analyte in an unknown has a reproducible, in-range abundance.
    # The queue row, repeat and noise seed may vary without changing its composition.
    lower, upper = min(standards.values(), default=0), max(standards.values(), default=1)
    if name in standards and upper > lower:
        fraction = (standards[name] - lower) / (upper - lower)
    else:
        fraction = random.Random(f"{name}:{line['id']}").uniform(0.2, 0.8)
    return 160.0 + 720.0 * fraction


def replay_request(database, task, turn=None, band_name=None):
    """Use the same published revision and physical CCDs as the acquisition."""
    turn = turn or {}
    geometry = turn.get("geometry")
    indices = turn.get("ccd_indices") or json.loads(task["ccd_indices_json"])
    name = task["sample_name"] if band_name is None else band_name
    method = ""
    if task["method_version_id"]:
        service = MethodService(database)
        with database.read() as db:
            snapshot = service.bind_snapshots(db).by_id(task["method_version_id"])
            if snapshot:
                method = snapshot.method.name
                conditions = snapshot.payload.get("conditions", {})
                if (conditions.get("simulation_model") == MethodSignal.model and task["task_kind"] == "sample"
                        and task["sample_kind"] != "preheat" and "lines" in turn):
                    # The immutable turn plan already resolves calibration, CCD selection
                    # and enabled lines. Reuse its coordinates, including for retries.
                    lines = {str(line["id"]): line for line in snapshot.payload["lines"]}
                    peaks = tuple((item["ccd_index"], item["point_index"],
                                   _emission_rate(lines.get(item["id"], item), name.strip().casefold(), task["sample_kind"]))
                                  for item in turn["lines"])
                    return MethodSignal(snapshot.content_sha256, peaks)
                # 蒸发和指定转角预热只记录角度，按原方法版本找回该角的标定。
                if not geometry and turn.get("multiple"):
                    angle = next((item for item in conditions.get("angle_exposures", [])
                                  if item.get("angle_deg") == turn.get("angle_deg")), {})
                    conditions = {**conditions, "dispersion_calibration_id": angle.get("dispersion_calibration_id")}
                if not geometry and conditions.get("dispersion_calibration_id"):
                    try:
                        geometry = service.bind_geometry(db, conditions).prepared_layout()
                    except MethodDomainError:
                        # A method without usable calibration has no physical nm mapping.
                        geometry = None
    if turn.get("reference_coefficients") and not turn.get("geometry"):
        geometry = {**(geometry or {}), "ws_cof": turn["reference_coefficients"]}
    return database.installation_dir, ReplayRequest(
        task["sample_kind"], name, method,
        geometry=geometry, indices=tuple(indices), pre=task["pre_excitation_seconds"],
        burn=task["burn_cycle_seconds"], dark=task["dark_cycle_seconds"],
        burn_count=task["burn_frame_count"], dark_count=task["dark_frame_count"],
        specimen=task["queue_item_id"] or 0)


def _seeded_acquisition_event(event: DeviceEvent, *, task: Row, phase: str, frame_index: int, replay=None) -> DeviceEvent:
    """The queue row is stable across retries and post-capture renaming."""
    return simulate_signal(
        event, sample_kind=task["sample_kind"], phase=phase, frame_index=frame_index,
        repeat_index=task["current_repeat_index"], specimen=task["queue_item_id"] or 0,
        cycle_seconds=task[f"{phase}_cycle_seconds"], replay=replay,
    )
