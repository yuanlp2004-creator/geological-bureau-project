"""Exercise the local archive through real simulator services in a scratch business database."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.db import Database
from backend.modules.acquisition import AcquisitionService
from backend.modules.devices import DeviceService, replay, ReplayRequest
from backend.modules.dispersion import DispersionService


def check_sources(path):
    stat = path.stat()
    catalog = replay._catalog(path, (stat.st_size, stat.st_mtime_ns))
    assert len(catalog) == 311
    reachable = 0
    for source in catalog:
        cfg = source.ignition
        _, sample, band, _ = source.bands[0]
        request = ReplayRequest(
            source.role, (sample or band) if source.role == "sample" else next(iter(source.labels)),
            next(iter(source.methods), ""), geometry=source.layout if source.role == "sample" else None,
            pre=cfg["pre_burn"], burn=cfg["burn_cyc"], dark=cfg["dark_cyc"],
            burn_count=cfg["burn_count"], dark_count=cfg["dark_count"])
        # Verify every non-empty source can be reached via a real combination of
        # label, CCD calibration, exposure, and seed. No file override is used.
        _, _, match = replay.choose(catalog, request, 0, 0)
        for seed in range(match["candidate_count"]):
            chosen, _, _ = replay.choose(catalog, request, seed, 0)
            if chosen == source:
                reachable += 1
                break
        else:
            raise AssertionError(f"Unreachable source: {source.sha}")
    assert sum(len(source.bands) for source in catalog) == 5025
    return reachable


def check_capture(db):
    service = AcquisitionService(db)
    settings = dict(task_kind="sample", sample_kind="normal", sample_name="D20",
                    ccd_indices=[0, 1, 2, 4, 5], storage_mode="full_interval",
                    burn_frame_count=20, dark_frame_count=3, pre_excitation_seconds=3,
                    burn_cycle_seconds=2, dark_cycle_seconds=2, sampling_period_seconds=2)
    task = service.create_task(dict(settings, name="同条件复测", repeat_count=2))
    task = service.start(task["id"])
    selected = {}
    for _ in range(60):
        if task["status"] == "completed":
            break
        adapter = service._adapters.get(task["id"])
        if adapter and adapter.replay:
            current = adapter.replay
            assert current.match["sample_match"] and current.match["timing_match"]
            selected[task["current_repeat_index"]] = current
        task = service.step(task["id"])
    assert task["status"] == "completed" and len(selected) == 2
    assert len({(x.source.sha, x.ordinal) for x in selected.values()}) == 2
    checked = 0
    with db.read() as con:
        for repeat, phase, index, ccd, blob in con.execute(
                "SELECT repeat_index,phase,frame_index,ccd_index,points_blob FROM acquisition_frames WHERE task_id=?",
                (task["id"],)):
            reference = replay.LINE.pack(*selected[repeat].line(phase, index, ccd))
            assert blob == reference
            checked += len(reference) // 2
    assert checked == 2 * 23 * 5 * 2048
    evap = service.create_task(dict(settings, name="蒸发", task_kind="evaporation", sample_name="D1A"))
    evap = service.start(evap["id"])
    assert evap["last_event"]["details"]["replay_match"]["sample_match"]
    assert evap["last_event"]["details"]["source_sha256"] != selected[0].source.sha
    service.stop(evap["id"])
    dispersion = DispersionService(db)
    task = dispersion.create_task(dict(name="GSD-7A", frame_count=20, dark_frame_count=5,
                                       pre_excitation_seconds=3, sampling_period_seconds=2))
    task = dispersion.start_task(task["id"])
    source = dispersion._adapters[task["id"]].replay
    assert source.match["sample_match"] and source.source.role == "dispersion"
    for _ in range(28):
        if task["status"] == "completed":
            break
        task = dispersion.step_task(task["id"])
    assert task["status"] == "completed"
    for phase, count in (("burn", 20), ("dark", 5)):
        frames = dispersion.frames(task["id"], ccd_index=0, phase=phase)
        assert len(frames) == count
        for i, frame in enumerate(frames):
            assert tuple(frame["points"]) == source.line(phase, i, 0)
    device = DeviceService(db)
    device.connect(1)
    first = device.start_debug({})["event"]
    second = device.step_debug()["event"]
    assert first["details"]["signal_profile"] == "alignment" and first["ccds"] != second["ccds"]
    device.stop_debug()
    device.disconnect()
    with db.read() as con:
        assert con.execute("SELECT count(*) FROM spectrum_bands").fetchone()[0] == 0
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    return dict(sample_points=checked, dispersion_points=25 * 2048, repeats=2, evaporation=True, alignment=True)


def main():
    directory = Path(os.environ["LOCALAPPDATA"]) / "cn.geospectrum.desktop"
    path = directory / replay.LIBRARY
    reachable = check_sources(path)
    (directory / "tmp").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory / "tmp") as temp:
        folder = Path(temp)
        link = folder / replay.LIBRARY
        link.parent.mkdir()
        link.hardlink_to(path)
        db = Database(folder / "isolated.sqlite3")
        db.initialize()
        print(json.dumps(dict(reachable=reachable, **check_capture(db))))


if __name__ == "__main__":
    main()
