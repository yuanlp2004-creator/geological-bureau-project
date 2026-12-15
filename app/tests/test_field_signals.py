from dataclasses import replace
import statistics

import pytest

from backend.modules.devices import AcqSimulatorAdapter, AcquisitionState, DeviceError, simulate_signal
from backend.modules.devices import field_signal


def raw_event(*, indices=range(6), mirror=False, slot=0, seed=0):
    adapter = AcqSimulatorAdapter()
    adapter.connect({"name": "field", "ccd_indices": list(indices), "mirror": mirror}, correlation_id="connect")
    return adapter.start_debug(sample="280-288.acq", seed=seed, fault_frame=None, turn_slot=slot, correlation_id="test")


def signal(event, frame=0, phase="burn", seconds=2, kind="normal", specimen=0):
    return simulate_signal(event, frame_index=frame, sample_kind=kind, phase=phase,
                           cycle_seconds=seconds, specimen=specimen)


def test_six_channel_template_and_independent_dark_golden():
    event = raw_event()
    burn = signal(event)
    dark = signal(event, phase="dark")
    assert burn.details["source_sha256"] == "586c8b5d5844ab7bd41727d8fd448f825d6ab61f683bb113ca9ab2cecf0c783e"
    assert burn.details["simulated_points_sha256"] == "4fd727ed87b65360251f2fb735bcdc473c70ba17c0c478010f7cce2635b7a373"
    assert dark.details["simulated_points_sha256"] == "0e34d6384ec001b3d0583b35a8055d67f71b2310ea8df87d9cb7b82f083915e2"
    assert [c["peak_position"] for c in burn.ccds] == [411, 1320, 1628, 1585, 290, 1951]
    assert [statistics.median(c["points"]) for c in dark.ccds] == pytest.approx([831, 859, 822, 893, 902, 909], abs=2)
    assert max(c["peak"] for c in dark.ccds) < 1100
    assert dark.ccds != signal(event, 1, "dark").ccds
    assert signal(burn) is burn
    serial = replace(event, details={"transport": "serial"})
    assert signal(serial) is serial
    fault = replace(event, event_type="fault", state=AcquisitionState.ERROR, ccds=[])
    assert signal(fault) is fault


def test_exposure_trajectory_and_queue_items_vary_without_changing_the_dark_offset():
    event = raw_event()
    first, second = signal(event), signal(event, 1)
    assert max(c["peak"] for c in second.ccds) == 53247
    assert first.ccds[1]["peak_position"] != second.ccds[1]["peak_position"]
    assert signal(event, specimen=1).ccds != signal(event, specimen=2).ccds
    assert signal(event, specimen=1).details["trajectory"] != signal(raw_event(seed=1)).details["trajectory"]
    assert signal(event, 254).ccds != first.ccds
    reference = first.ccds[0]["points"][411]
    dark = signal(event, phase="dark").ccds[0]["points"][411]
    half = signal(event, seconds=1).ccds[0]["points"][411]
    blank = signal(event, kind="blank").ccds[0]["points"][411]
    assert (half - dark) / (reference - dark) == pytest.approx(0.5, abs=0.003)
    assert (blank - dark) / (reference - dark) == pytest.approx(0.03, abs=0.003)
    assert signal(event, phase="dark", kind="blank").ccds == signal(event, phase="dark").ccds


@pytest.mark.parametrize("kind", ["normal", "alignment", "dispersion"])
def test_scenarios_preserve_legacy_mirror_and_ccd_subset(kind):
    peaks = []
    for slot in range(3):
        normal = signal(raw_event(slot=slot), kind=kind)
        subset = signal(raw_event(slot=slot, indices=[4, 0]), kind=kind)
        mirror = signal(raw_event(slot=slot, indices=[1, 5], mirror=True), kind=kind)
        assert subset.ccds == [normal.ccds[4], normal.ccds[0]]
        for ccd, reversed_ccd in zip(subset.ccds, mirror.ccds):
            assert reversed_ccd["points"] == ccd["points"][::-1]
            assert reversed_ccd["peak_position"] == reversed_ccd["points"].index(ccd["peak"])
        peaks.append(normal.ccds[0]["peak_position"])
    assert len(set(peaks)) == 3


def test_missing_template_refuses_alignment_and_clears_session(tmp_path, monkeypatch):
    adapter = AcqSimulatorAdapter()
    adapter.connect({"name": "field"}, correlation_id="connect")
    field_signal._profiles.cache_clear()
    monkeypatch.setattr(field_signal, "files", lambda _: tmp_path)
    with pytest.raises(DeviceError) as failure:
        adapter.start_debug(sample="280-288.acq", seed=0, fault_frame=None, correlation_id="test", alignment=True)
    assert failure.value.code == "simulation_resource_invalid"
    assert adapter.state == AcquisitionState.CONNECTED and adapter.session_id is None
