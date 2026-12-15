"""Small synthetic fixtures. No field files, Jet or production database required."""
from dataclasses import replace
import hashlib
import json
import sqlite3

import pytest

from backend.modules.devices import AcqSimulatorAdapter, DeviceError, ReplayRequest, simulate_signal
from backend.modules.devices import replay
from tools.build_simulation_library import SCHEMA, pack


def layout(start):
    return {"ws_cof": [0, 100, -100 * start], "gap_points": [700] * 5}


def source(name="sample", start=250, seconds=2, method="au", sample="d20", role="sample"):
    return replay.Source(name, role, frozenset({method}), frozenset({name}), layout(start),
                         dict(pre_burn=3, burn_cyc=seconds, dark_cyc=seconds, burn_count=2, dark_count=3),
                         ((0, sample, "", ""),))


def test_selection_uses_name_method_calibrated_ccds_and_both_cycles():
    entries = [source(), source("short", 200), source("fast", seconds=1), source("other", method="ag"),
               source("new", sample="d21"), source("std", sample="s7"), source("lamp", role="alignment"),
               source("disp", role="dispersion"), replace(source("invalid"), bands=())]
    request = ReplayRequest("normal", " Ｄ20 ", "AU", layout(250), (0, 4), 3, 2, 2, 2, 3)

    def pick(**kwargs):
        return replay.choose(entries, replace(request, **kwargs), 0, 0)[0].sha

    assert pick() == "sample"
    assert pick(geometry=layout(200)) == "short"
    assert pick(method="Ag") == "other"
    assert pick(burn=1, dark=1) == "fast"
    assert pick(name="D21") == "new"
    assert pick(name="S2", kind="standard") == "std"
    assert pick(kind="dispersion") == "disp"
    assert pick(kind="dispersion", name="Hg") == "lamp"
    assert pick(kind="alignment") == "lamp"


@pytest.fixture
def library(tmp_path, monkeypatch):
    file = tmp_path / replay.LIBRARY
    file.parent.mkdir()
    db = sqlite3.connect(file)
    db.executescript(SCHEMA)
    s = source()
    db.execute("INSERT INTO sources VALUES (?,?,?,?,?,?,?,?)",
               ("sample", "cmt", '["a.cmt"]', 0, 0, json.dumps(s.layout), json.dumps(s.ignition), 3))
    for i in range(3):
        def encode(values):
            return b"".join(replay.LINE.pack(*([val + c] * 2047 + [val + c + 1]))
                            for val in values for c in range(6))
        burn = encode([1200 + i, 1600 + i])
        dark = encode([800, 801, 799])
        db.execute("INSERT INTO bands VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("sample", i, i, i, "D20", "", "", None, 0, "[]" if i != 1 else '[{"index":0}]',
                    hashlib.sha256(burn).hexdigest(), hashlib.sha256(dark).hexdigest(), pack(burn), pack(dark)))
    db.commit()
    monkeypatch.setattr(replay, "CATALOG_SHA", replay.catalog_hash(db))
    db.close()
    return tmp_path


def test_replay_exact_frame_bad_exclusion_mirror_and_resampling(library):
    request = ReplayRequest("normal", "D20", pre=3, burn=2)
    run = replay.select_replay(library, request, 0, 0)
    assert {run.ordinal, replay.select_replay(library, request, 1, 0).ordinal} == {0, 2}
    adapter = AcqSimulatorAdapter()
    adapter.connect({"name": "test", "ccd_indices": [1], "mirror": True}, correlation_id="connect")
    event = adapter.start_debug(sample="280-288.acq", seed=0, fault_frame=None, correlation_id="sample",
                                library=(library, request))
    assert adapter.replay == run

    def read(phase="burn", seconds=2, index=0):
        return simulate_signal(event, phase=phase, sample_kind="normal", cycle_seconds=seconds,
                               frame_index=index, replay=run)

    assert read().ccds[0]["points"] == list(run.line("burn", 0, 4))[::-1]
    assert read().details["raw_replay"]
    assert read("dark", index=2).ccds[0]["points"][1] == 803
    assert read(seconds=4).ccds[0]["points"][1] == 2004 + 2 * run.ordinal
    assert read(seconds=1).ccds[0]["points"][1] == pytest.approx(1004 + run.ordinal / 2, abs=2)
    assert read(index=255).details["extended"]
    serial = replace(event, details={"transport": "serial"})
    assert simulate_signal(serial, phase="burn", sample_kind="normal", frame_index=0, replay=run) is serial
    adapter.stop_debug(correlation_id="stop")
    assert adapter.replay is None


@pytest.mark.parametrize("damage", ["UPDATE bands SET burn=x'12'", "DELETE FROM bands"])
def test_damaged_library_is_never_silently_used(library, damage):
    db = sqlite3.connect(library / replay.LIBRARY)
    db.execute(damage)
    db.commit()
    db.close()
    adapter = AcqSimulatorAdapter()
    adapter.connect({"name": "test"}, correlation_id="connect")
    with pytest.raises(DeviceError) as err:
        adapter.start_debug(sample="280-288.acq", seed=0, fault_frame=None, correlation_id="sample",
                            library=(library, ReplayRequest("normal")))
    assert err.value.code == "simulation_library_invalid"
    assert adapter.session_id is None and adapter.replay is None
