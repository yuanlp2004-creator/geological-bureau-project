from __future__ import annotations

import hashlib
import gc
import struct
import sys
import tracemalloc
import uuid
from importlib.resources import files
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from backend.db import Database
from backend.modules.devices import (
    AcqSimulatorAdapter,
    DeviceError,
    parse_acq_frame,
    screen_conversion,
    validate_profile,
)


SAMPLES = {
    "280-288.acq": "ef130de0bde91cdb084333002207493380ad4b776fc2ce1c6960d19e0e164c0c",
    "291-299.acq": "9ccf429c0b89e873711a400fba9267711f0287279c39593988a2ed4cb01294e2",
    "303-310.acq": "b031f17cbc3c207a1213cba0abf351f3ccb011adcde8542e4ae9c85d322fd297",
}
SAMPLE_ROOT = files("backend.resources.simulator")


def test_s11_packaged_acq_samples_match_frame_contract_and_ccd_order() -> None:
    for name, expected_hash in SAMPLES.items():
        payload = SAMPLE_ROOT.joinpath(name).read_bytes()
        parsed = parse_acq_frame(payload)
        assert len(payload) == 24579
        assert hashlib.sha256(payload).hexdigest() == expected_hash
        assert parsed["frame_size"] == 8193
        assert parsed["headers"] == [0, 0, 0]
        assert len(parsed["ccds"]) == 6
        # The non-mirrored mapping follows the Delphi Acq2Ccd order: CCD1 is
        # the second slot of the last frame and CCD6 the first slot of frame 1.
        raw = parsed["raw_frames"]
        assert parsed["ccds"][0]["points"][0] == raw[2][1]
        assert parsed["ccds"][5]["points"][0] == raw[0][0]


def test_s11_rejects_incomplete_and_fault_headers_with_offsets() -> None:
    payload = SAMPLE_ROOT.joinpath("280-288.acq").read_bytes()
    with pytest.raises(DeviceError) as incomplete:
        parse_acq_frame(payload[:-1])
    assert incomplete.value.code == "acq_frame_incomplete"
    assert incomplete.value.details["offset"] == 24578
    broken = bytearray(payload)
    broken[8193] = 9
    with pytest.raises(DeviceError) as header:
        parse_acq_frame(bytes(broken))
    assert header.value.code == "acq_frame_header_invalid"
    assert header.value.details == {"offset": 8193, "frame_index": 1, "raw_header": 9}


def test_s11_profile_boundaries_and_screen_conversion() -> None:
    profile = validate_profile({"name": "test", "ccd_indices": [0, 1, 2, 4, 5]})
    conversion = screen_conversion(profile)
    assert conversion["pixels_per_mm"] == pytest.approx(1920 / 40.92)
    assert conversion["point_width_px"] == pytest.approx(14 / 1000 * 1920 / 40.92)
    with pytest.raises(DeviceError, match="unsupported baud"):
        validate_profile({"name": "bad", "baud_rate": 12345})
    with pytest.raises(DeviceError, match="duplicate"):
        validate_profile({"name": "bad", "ccd_indices": [0, 0]})


def test_s11_ten_thousand_frames_cover_thirty_virtual_minutes_with_bounded_memory() -> None:
    adapter = AcqSimulatorAdapter()
    profile = validate_profile({"name": "endurance", "ccd_indices": [0, 1, 2, 4, 5]})
    adapter.connect(profile, correlation_id=str(uuid.uuid4()))
    adapter.start_debug(sample="280-288.acq", seed=11, fault_frame=None, correlation_id=str(uuid.uuid4()))
    gc.collect()
    tracemalloc.start()
    baseline, _ = tracemalloc.get_traced_memory()
    event = None
    for frame_index in range(1, 10_001):
        event = adapter.step_debug(correlation_id=str(uuid.uuid4()))
        assert event.frame_index == frame_index
    gc.collect()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert event is not None
    assert event.details["virtual_time_ms"] == 10_000_000
    assert event.details["virtual_time_ms"] >= 30 * 60 * 1000
    assert current - baseline < 256 * 1024
    assert peak - baseline < 1024 * 1024
    stopped = adapter.stop_debug(correlation_id=str(uuid.uuid4()))
    assert stopped.frame_index == 10_000
    assert adapter.diagnostics()["connected"] is True


@pytest.fixture()
def device_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SPECTRUM_DATA_DIR", str(tmp_path))
    import backend.config as config_module
    import backend.main as main_module

    test_config = config_module.AppConfig(data_dir=tmp_path)
    application = main_module.create_app(test_config)
    runtime = application.state.runtime
    with TestClient(application) as client:
        assert (
            client.post(
                "/api/v1/auth/bootstrap", json={"username": "operator", "password": "correct-horse"}
            ).status_code
            == 201
        )
        token = client.post("/api/v1/auth/login", json={"username": "operator", "password": "correct-horse"}).json()[
            "access_token"
        ]
        yield client, runtime, {"Authorization": f"Bearer {token}"}


def test_s11_api_debug_is_audited_and_does_not_create_records(device_client) -> None:
    client, runtime, headers = device_client
    assert client.get("/api/v1/devices/profiles").status_code == 401
    profiles = client.get("/api/v1/devices/profiles", headers=headers)
    assert profiles.status_code == 200
    profile = profiles.json()[0]
    connected = client.post("/api/v1/devices/connect", headers=headers, json={"profile_id": profile["id"]})
    assert connected.status_code == 200, connected.text
    assert connected.json()["diagnostics"]["connected"] is True
    started = client.post("/api/v1/devices/debug/start", headers=headers, json={"sample": "280-288.acq", "seed": 19})
    assert started.status_code == 200, started.text
    assert len(started.json()["event"]["ccds"]) == 5
    stepped = client.post("/api/v1/devices/debug/step", headers=headers)
    assert stepped.status_code == 200
    initial, following = started.json()["event"], stepped.json()["event"]
    assert initial["details"]["signal_profile"] == "alignment-0"
    assert initial["details"]["source_sha256"].startswith("1225cf66d")
    assert initial["details"]["simulated_points_sha256"] != following["details"]["simulated_points_sha256"]
    assert all(a["points"] != b["points"] for a, b in zip(initial["ccds"], following["ccds"]))
    stopped = client.post("/api/v1/devices/debug/stop", headers=headers)
    assert stopped.status_code == 200
    with runtime.database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM sample_queues").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM spectrum_bands").fetchone()[0] == 0
        actions = {row[0] for row in db.execute("SELECT action FROM audit_events WHERE target_type='device'")}
    assert {"device.connect", "device.debug.start", "device.debug.step", "device.debug.stop"}.issubset(actions)
    assert stopped.json()["sample_records_created"] == 0
    assert stopped.json()["spectrum_records_created"] == 0


def test_ccd_drift_is_saved_with_slots_and_rejects_invalid_updates(device_client):
    client, runtime, headers = device_client
    profile = client.get("/api/v1/devices/profiles", headers=headers).json()[0]
    url = f"/api/v1/devices/profiles/{profile['id']}"
    assert profile["allow_ccd_drift_um"] == 300
    assert client.patch(url, json={"allow_ccd_drift_um": 350}).status_code == 401
    for invalid in (199, 501, 300.5):
        assert client.patch(url, headers=headers, json={"allow_ccd_drift_um": invalid}).status_code == 422
    saved = client.patch(url, headers=headers, json={"ccd_indices": [0, 1, 2, 3, 4, 5], "allow_ccd_drift_um": 350})
    assert saved.status_code == 200, saved.text
    assert saved.json()["ccd_indices"] == [0, 1, 2, 3, 4, 5]
    assert client.patch(url, headers=headers, json={"port": 4}).status_code == 200
    assert client.get(url, headers=headers).json()["allow_ccd_drift_um"] == 350
    other = client.post("/api/v1/devices/profiles", headers=headers, json={"name": "Other device"})
    assert other.status_code == 201, other.text
    assert other.json()["allow_ccd_drift_um"] == 300
    with runtime.database.read() as db:
        assert db.execute("SELECT DISTINCT allow_drift_um FROM ccd_layouts").fetchone()[0] == 300


def test_debug_angle_switch_before_and_during_observation(device_client, monkeypatch):
    client, runtime, headers = device_client
    from backend.modules.methods import MethodService
    monkeypatch.setattr(MethodService, "current_working_angles", lambda self: [17, 4])
    url = "/api/v1/devices/debug/turn"
    profile = client.get("/api/v1/devices/profiles", headers=headers).json()[0]["id"]
    def turn(angle):
        return client.post(url, headers=headers, json={"profile_id": profile, "angle_deg": angle})
    assert client.post(url, json={"profile_id": profile, "angle_deg": 17}).status_code == 401
    assert turn(17).status_code == 409
    assert client.post("/api/v1/devices/connect", headers=headers, json={"profile_id": profile}).is_success
    assert turn(17).json()["current_angle_deg"] == 17
    started = client.post("/api/v1/devices/debug/start", headers=headers, json={}).json()
    assert started["event"]["details"]["angle_deg"] == 17
    assert turn(4).json()["simulated"] is True
    assert turn(5).status_code == 409
    frame = client.post("/api/v1/devices/debug/step", headers=headers).json()
    assert frame["session_id"] == started["session_id"]
    assert frame["event"]["ccds"] and frame["event"]["details"]["angle_deg"] == 4
    assert started["event"]["details"]["signal_profile"] == "alignment-0"
    assert frame["event"]["details"]["signal_profile"] == "alignment-1"
    assert frame["event"]["ccds"][0]["peak_position"] != started["event"]["ccds"][0]["peak_position"]
    assert client.get(url, headers=headers).json()["current_angle_deg"] == 4
    assert client.post("/api/v1/devices/disconnect", headers=headers).is_success
    assert client.get(url, headers=headers).json()["current_angle_deg"] is None
    with runtime.database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='device.debug.turn'").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM spectrum_bands").fetchone()[0] == 0
