"""Capture and review must agree on raw integrations, precision and read boundaries."""

from __future__ import annotations

import hashlib
import struct

import pytest

from backend.db import Database, utc_now
from backend.modules.acquisition import average_points
from backend.modules.dispersion import DispersionService
from backend.modules.integrations import DamagedFrame, IntegrationTrace, MissingFrames
from backend.modules.spectrum_observation import ExposureFrames


def test_period_scaling_and_dark_floor_are_identical_in_capture_and_review():
    burns = [[1, 65535, 8], [2, 65534, 25]]
    darks = [[4, 0, 7], [5, 1, 8]]
    # The mean is rounded only at the float32 storage boundary.
    expected = struct.pack("<3f", 0.1, (65535 + 65534) / 6 - 1 / 4, (8 + 25) / 6 - 15 / 4)
    capture = average_points([struct.pack("<3H", *row) for row in burns],
                             [struct.pack("<3H", *row) for row in darks], 3,
                             burn_cycle_seconds=3, dark_cycle_seconds=2)
    assert capture == expected
    observation = ExposureFrames(burns, darks, 3, 2)
    assert struct.pack("<3f", *observation.mean(1, 2)) == expected
    assert observation.mean(2, 2)[0] == struct.unpack("<f", struct.pack("<f", 0.1))[0]


@pytest.mark.parametrize("point", [None, 0, 1])
def test_interleaved_file_and_capture_use_the_same_physical_column(point):
    capture = IntegrationTrace(2, point)
    legacy = IntegrationTrace(2, point)
    for phase, rows in (("burn", [[3, 4], [7, 8]]), ("dark", [[11, 12]])):
        frames = [dict(frame_index=i, points=row) for i, row in enumerate(rows)]
        capture.add_frames(phase, frames, len(rows))
        blob = b"".join(struct.pack("<4H", 99, 98, *row) for row in rows)
        legacy.add_interleaved(phase, blob, len(rows), hashlib.sha256(blob).hexdigest(), ccd=1, ccd_count=2)
    assert legacy.details() == capture.details()
    if point == 1:
        assert [(row["phase"], row["integration"], row["value"]) for row in legacy.details()["rows"]] == [
            ("burn", 1, 4), ("burn", 2, 8), ("dark", 1, 12),
        ]


def test_a_single_point_still_requires_integrity_of_the_whole_source():
    trace = IntegrationTrace(2, 1)
    blob = struct.pack("<4H", 1, 2, 3, 4)
    digest = hashlib.sha256(blob).hexdigest()
    with pytest.raises(DamagedFrame):
        trace.add_interleaved("burn", bytes(2) + blob[2:], 1, digest, ccd=1, ccd_count=2)
    with pytest.raises(MissingFrames):
        trace.add_frames("burn", [{"frame_index": 1, "points": [3, 4]}], 1)
    with pytest.raises(DamagedFrame):
        trace.add_frames("burn", [{"frame_index": 0, "points": [4]}], 1)
    assert not trace


def test_task_creation_uses_caller_settings_and_rolls_back_with_them(tmp_path):
    database = Database(tmp_path / "settings.sqlite3")
    database.initialize()
    service = DispersionService(database)
    with pytest.raises(RuntimeError, match="rollback"):
        with database.write() as db:
            db.execute("INSERT OR REPLACE INTO app_settings(key,value_json,updated_at) VALUES (?,?,?)",
                       ("analysis.dispersion_allow_gap_error_um", "240", utc_now()))
            task = service.create_task({"name": "test"}, connection=db)
            assert task["residual_limit_points"] == pytest.approx(240 / task["layout"]["point_width_um"])
            raise RuntimeError("rollback")
    with database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM dispersion_tasks").fetchone()[0] == 0


def test_completed_spectrum_keeps_its_read_snapshot_across_a_concurrent_commit(tmp_path, monkeypatch):
    database = Database(tmp_path / "view.sqlite3")
    database.initialize()
    service = DispersionService(database)
    task_id = service.create_task(dict(name="before", frame_count=1, dark_frame_count=0,
                                       ccd_indices=[0], pre_excitation_seconds=0))["id"]
    service.start_task(task_id)
    for _ in range(6):
        if service.step_task(task_id)["status"] == "completed":
            break

    read_frames = service.repository.read_frames
    observed = []

    def concurrent_read(db, identifier, **filters):
        with database.write() as writer:
            writer.execute("UPDATE dispersion_tasks SET name='after' WHERE id=?", (identifier,))
        observed.append(db.execute("SELECT name FROM dispersion_tasks WHERE id=?", (identifier,)).fetchone()[0])
        return read_frames(db, identifier, **filters)

    monkeypatch.setattr(service.repository, "read_frames", concurrent_read)
    snapshot = service.spectrum_snapshot(task_id, 0)
    assert observed == ["before"] and snapshot["record"]["name"] == "before"
    assert len(snapshot["frames"]) == 1
    assert service.get_task(task_id)["name"] == "after"
