"""Exercise the persisted desktop guard and the owned backend on isolated data."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import time
from unittest.mock import Mock

import httpx
from fastapi.testclient import TestClient

from backend import __version__
from backend.config import AppConfig
from backend.db import Database
from backend.main import create_app
from backend.modules.devices import serial_acq
from backend.runtime import Runtime
from backend.sidecar_recovery import MARKER_NAME, SidecarRecovery


APP = Path(__file__).resolve().parents[1]
GENERATION = "7" * 32
KEY = "1" * 32


def starting_marker(state_dir: Path):
    state_dir.mkdir(exist_ok=True)
    (state_dir / MARKER_NAME).write_text(
        json.dumps({"generation": GENERATION, "state": "starting"}), encoding="utf-8",
    )


def state(state_dir: Path) -> str:
    return json.loads((state_dir / MARKER_NAME).read_text(encoding="utf-8"))["state"]


def test_install_requires_matching_authorized_idle_sidecar(tmp_path, monkeypatch):
    starting_marker(tmp_path)
    recovery = SidecarRecovery(tmp_path, GENERATION, reconcile=False)
    runtime = Runtime(AppConfig(data_dir=tmp_path), sidecar_recovery=recovery, process_key=KEY)
    url = f"/api/v1/devices/prepare-update?version={__version__}"
    with TestClient(create_app(runtime=runtime), headers={"X-GeoSpectrum-Process-Key": KEY}) as client:
        assert client.post(url).status_code == 401
        creds = {"username": "operator", "password": "correct-horse"}
        client.post("/api/v1/auth/bootstrap", json=creds).raise_for_status()
        auth = client.post("/api/v1/auth/login", json=creds).raise_for_status().json()
        client.headers["Authorization"] = f"Bearer {auth['access_token']}"
        assert client.post(url + "9").status_code == 403
        assert recovery.begin_request()
        assert not client.post(url).raise_for_status().json()["safe_to_exit"]
        recovery.end_request()
        with monkeypatch.context() as patch:
            patch.setattr(runtime.acquisition_service(), "capture_is_active", lambda: True)
            assert not client.post(url).raise_for_status().json()["safe_to_exit"]
        assert not runtime.device_exit_gate.is_set()
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "shutdown", lambda: [{"message": "未确认停机"}])
            assert not client.post(url).raise_for_status().json()["safe_to_exit"]
        assert client.post(url).raise_for_status().json()["safe_to_exit"]
        assert runtime.device_exit_gate.is_set()
        assert client.post("/api/v1/auth/login", json=creds).status_code == 409


def test_recovery_leaves_safe_waiting_points_and_ends_lost_sessions(tmp_path):
    config = AppConfig(data_dir=tmp_path)
    fixture = runpy.run_path(str(Path(__file__).with_name("test_sample_turn_integration.py")))
    database, method = fixture["seed"](tmp_path)
    runtime = Runtime(config, database=database)
    captures = runtime.acquisition_service()
    waiting_repeat = captures.create_task({"sample_name": "repeat", "ccd_indices": [0], "repeat_count": 2})["id"]
    repeat = fixture["finish_repeat"](captures, waiting_repeat)
    assert repeat["status"] == "between_repeats"
    waiting_turn = captures.create_task({
        "sample_name": "angle", "method_id": method, "method_version": 2, "repeat_count": 1,
    })["id"]
    turn = captures.start(waiting_turn, turn_index=0, single_turn=True)
    for _ in range(10):
        if turn["status"] == "paused":
            break
        turn = captures.step(waiting_turn, single_repeat=True)
    assert turn["status"] == "paused" and turn["turns"]["awaiting_turn"]
    paused_capture, active_capture = [captures.create_task({"sample_name": name, "ccd_indices": [0]})["id"]
                                      for name in ("pause", "active")]
    captures.start(paused_capture)
    captures.pause(paused_capture)
    captures.start(active_capture)
    dispersion = runtime.dispersion_service()
    dispersion_id = dispersion.create_task({"name": "partial", "ccd_indices": [0], "frame_count": 4})["id"]
    dispersion.start_task(dispersion_id)
    dispersion.step_task(dispersion_id)
    dispersion.step_task(dispersion_id)
    saved_frames = dispersion.frames(dispersion_id)
    assert saved_frames and dispersion.get_task(dispersion_id)["status"] == "burn"
    starting_marker(tmp_path)
    recovery = SidecarRecovery(tmp_path, GENERATION, reconcile=True)
    restarted = Runtime(config, database=database, sidecar_recovery=recovery)
    restarted.start_sidecar_recovery()
    assert state(tmp_path) == "idle"
    results = {task["id"]: task for task in restarted.acquisition_service().list_tasks()}
    assert results[waiting_repeat]["status"] == "between_repeats"
    assert results[waiting_repeat]["samples"][0]["result_sha256"] == repeat["samples"][0]["result_sha256"]
    assert results[waiting_turn]["status"] == "paused"
    assert results[waiting_turn]["turns"]["awaiting_turn"]
    for task_id in (paused_capture, active_capture):
        assert results[task_id]["status"] == "failed"
        assert results[task_id]["failure_code"] == "acquisition_interrupted"
    recovered_dispersion = restarted.dispersion_service()
    interrupted = recovered_dispersion.get_task(dispersion_id)
    assert interrupted["status"] == "failed" and interrupted["failure_code"] == "dispersion_interrupted"
    assert recovered_dispersion.frames(dispersion_id) == saved_frames
    recovered = restarted.acquisition_service()
    assert recovered.start(waiting_repeat)["status"] in {"pre_excitation", "countdown"}
    assert recovered.start(waiting_turn, turn_index=1, single_turn=True)["status"] in {"pre_excitation", "countdown", "burn"}


def test_guarded_launch_migrates_legacy_directory_and_owns_normal_exit(tmp_path):
    legacy = tmp_path / "GeoSpectrum"
    legacy.mkdir()
    database = Database(legacy / "geospectrum.sqlite3")
    database.initialize()
    source_digest = hashlib.sha256(database.path.read_bytes()).hexdigest()
    data_dir = tmp_path / "cn.geospectrum.desktop"
    state_dir = tmp_path / "cn.geospectrum.desktop.sidecar"
    starting_marker(state_dir)
    assert not data_dir.exists()
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    env = os.environ | {
        "SPECTRUM_DATA_DIR": str(data_dir),
        "GEOSPECTRUM_LEGACY_DATA_DIR": str(legacy),
        "GEOSPECTRUM_SIDECAR_STATE_DIR": str(state_dir),
        "GEOSPECTRUM_SIDECAR_GENERATION": GENERATION,
        "GEOSPECTRUM_SIDECAR_RECONCILE": "0",
    }
    with (tmp_path / "backend.log").open("wb") as log, subprocess.Popen(
        [sys.executable, "-m", "backend.sidecar_entry", "--port", str(port)],
        cwd=APP, env=env, stdin=subprocess.PIPE, stdout=log, stderr=log,
    ) as worker:
        try:
            assert worker.stdin is not None
            worker.stdin.write(f"{KEY}\n".encode("ascii"))
            worker.stdin.flush()
            creds = {"username": "spectrum", "password": "spectrum"}
            deadline = time.monotonic() + 30
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", timeout=httpx.Timeout(10, connect=2),
                headers={"X-GeoSpectrum-Process-Key": KEY},
            ) as client:
                while time.monotonic() < deadline and worker.poll() is None:
                    try:
                        if client.get("/health").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(.08)
                else:
                    log.flush()
                    raise AssertionError((tmp_path / "backend.log").read_text(encoding="utf-8", errors="replace"))
                assert state(state_dir) == "idle"
                assert json.loads((data_dir / "legacy-data-migration.json").read_text(encoding="utf-8"))["legacy_preserved"]
                assert hashlib.sha256(database.path.read_bytes()).hexdigest() == source_digest
                assert client.get("/api/v1/auth/status").raise_for_status().json()["bootstrapped"]
                auth = client.post("/api/v1/auth/login", json=creds).raise_for_status().json()
                assert auth["user"]["roles"] == ["system_administrator"]
                client.headers["Authorization"] = f"Bearer {auth['access_token']}"
                root = "/api/v1/acquisitions/tasks"
                task = client.post(root, json={"sample_name": "A001", "ccd_indices": [0]}).raise_for_status().json()
                started = client.post(f"{root}/{task['id']}/start").raise_for_status().json()
                assert started["status"] == "pre_excitation"
                time.sleep(.6)
                assert state(state_dir) == "busy"
                client.post(f"{root}/{task['id']}/stop").raise_for_status()
                deadline = time.monotonic() + 3
                while state(state_dir) != "idle" and time.monotonic() < deadline:
                    time.sleep(.05)
                assert state(state_dir) == "idle"
                assert client.post("/api/v1/devices/prepare-exit").raise_for_status().json()["safe_to_exit"]
            worker.stdin.write(b"\n")
            worker.stdin.flush()
            assert worker.wait(timeout=8) == 0
            assert state(state_dir) == "closed"
        finally:
            if worker.poll() is None:
                worker.kill()


def test_restarted_backend_accepts_serial_connections_with_a_legacy_stop_flag(tmp_path, monkeypatch):
    (tmp_path / MARKER_NAME).write_text(json.dumps({
        "generation": GENERATION, "state": "starting", "pending_stop": True,
    }), encoding="utf-8")
    recovery = SidecarRecovery(tmp_path, GENERATION, reconcile=True)
    runtime = Runtime(AppConfig(data_dir=tmp_path), sidecar_recovery=recovery, process_key=KEY)
    port = Mock(spec=["reset_input_buffer", "reset_output_buffer", "close"])
    open_port = Mock(return_value=port)
    monkeypatch.setattr(serial_acq.serial, "Serial", open_port)
    with TestClient(create_app(runtime=runtime), headers={"X-GeoSpectrum-Process-Key": KEY}) as client:
        assert state(tmp_path) == "idle"
        creds = {"username": "operator", "password": "correct-horse"}
        client.post("/api/v1/auth/bootstrap", json=creds).raise_for_status()
        auth = client.post("/api/v1/auth/login", json=creds).raise_for_status().json()
        client.headers["Authorization"] = f"Bearer {auth['access_token']}"
        profile = runtime.devices_service().create_profile({"name": "serial", "transport": "serial", "port": 12})
        device = "/api/v1/devices"
        diagnostics = client.get(f"{device}/diagnostics").raise_for_status().json()["adapter"]
        assert "previous_stop_pending" not in diagnostics
        connected = client.post(f"{device}/connect", json={"profile_id": profile["id"]}).raise_for_status()
        assert connected.json()["diagnostics"]["connected"] is True
        assert open_port.call_count == 1
        assert open_port.call_args.kwargs["port"] == "COM12"
        assert state(tmp_path) == "busy"
        client.post(f"{device}/disconnect").raise_for_status()
        port.close.assert_called_once()
        assert client.post(f"{device}/prepare-exit").raise_for_status().json()["safe_to_exit"]
    recovery.finish_shutdown()
    assert state(tmp_path) == "closed"
