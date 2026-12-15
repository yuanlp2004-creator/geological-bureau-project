from __future__ import annotations

import hashlib
import struct
import sys
import threading
import time
from collections import deque
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.db import Database
from backend.config import AppConfig
from backend.modules.devices import DeviceError, DeviceService, SerialAcqAdapter, validate_profile
from backend.modules.devices import serial_acq
from backend.modules.acquisition import AcquisitionService, AcquisitionError
from backend.modules.dispersion import DispersionService, DispersionError
from backend.runtime import Runtime


def transfer(value: int) -> bytes:
    return (b"\x00" + struct.pack("<4096H", *([value] * 4096))) * 3


class Wire:
    """Fragmented byte stream at the Serial boundary, never the simulator."""
    def __init__(self, payloads, *, write_limit=None, stop_replies=None):
        self.payload = bytearray(b"".join(payloads))
        self.writes = []
        self.resets = []
        self.buffer_requests = []
        self.closed = False
        self.write_limit = write_limit
        self.stop_replies = deque(stop_replies) if stop_replies is not None else None

    def write(self, data):
        self.writes.append(bytes(data))
        if data == b"\x00" and self.stop_replies is not None:
            self.payload.extend(self.stop_replies.popleft())
        return min(len(data), self.write_limit) if self.write_limit is not None else len(data)

    def read(self, count):
        if not self.payload:
            time.sleep(.001)
        count = min(count, 113, len(self.payload))
        data = bytes(self.payload[:count])
        del self.payload[:count]
        return data

    def reset_input_buffer(self):
        self.resets.append("rx")

    def reset_output_buffer(self):
        self.resets.append("tx")

    def set_buffer_size(self, *, rx_size, tx_size):
        self.buffer_requests.append((rx_size, tx_size))

    def close(self):
        self.closed = True


@pytest.fixture
def serial_wires(monkeypatch):
    scripts = deque()
    opened = []
    def open_wire(**settings):
        wire = scripts.popleft()
        wire.settings = settings
        opened.append(wire)
        return wire
    monkeypatch.setattr(serial_acq.serial, "Serial", open_wire)
    return scripts, opened


@pytest.fixture
def wire_factory(serial_wires, monkeypatch):
    # Only scheduling waits are accelerated. Real framing, command encoding,
    # partial reads, database writes, state machines and errors execute normally.
    monkeypatch.setattr(SerialAcqAdapter, "_wait_until", lambda self, deadline: not self._cancel.is_set())
    return serial_wires


def connected(wire_factory, wire, *, on_notice=None):
    wire_factory[0].append(wire)
    adapter = SerialAcqAdapter(on_notice=on_notice)
    profile = validate_profile({"name": "serial", "transport": "serial"})
    event = adapter.connect(profile, correlation_id="test")
    assert event.details["instrument_verified"] is False
    return adapter


def wait_for(check, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError("serial operation did not settle")


def test_legacy_wire_command_order_fragments_transition_and_original_points(wire_factory):
    original = files("backend.resources.simulator").joinpath("280-288.acq").read_bytes()
    wire = Wire([original, transfer(300), transfer(65000), transfer(20)])
    adapter = connected(wire_factory, wire)
    adapter.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=2, dark_seconds=1,
                            dark_count=1, correlation_id="golden")
    adapter.begin_capture()
    adapter._worker.join(2)
    assert not adapter._worker.is_alive()
    events = [adapter.next_capture_event() for _ in range(3)]
    assert [(e.details["phase"], e.details["phase_index"]) for e in events] == [("burn", 0), ("burn", 1), ("dark", 0)]
    assert events[0].details["sha256"] == hashlib.sha256(original).hexdigest()
    assert events[1].ccds[0]["points"] == [300] * 2048
    assert events[2].ccds[0]["points"] == [20] * 2048
    assert wire.writes == [bytes.fromhex("f0000404f0"), b"\x04", b"\x00"]
    assert wire.settings["stopbits"] == 2 and wire.settings["bytesize"] == 8
    assert wire.settings["parity"] == "N" and wire.settings["baudrate"] == 460800
    assert wire.settings["write_timeout"] == .1
    assert not any(wire.settings[key] for key in ("xonxoff", "rtscts", "dsrdtr"))
    assert adapter.diagnostics()["stop_confirmed"]
    adapter.disconnect(correlation_id="done")
    assert wire.closed and len(wire.writes) == 3


@pytest.mark.parametrize("burns,darks,expected", [
    (1, 0, ["f0000402f0", "00"]),
    (3, 0, ["f0000404f0", "00"]),
    (1, 2, ["f0000404f0", "04", "00"]),
])
def test_legacy_single_last_burn_and_last_dark_end_commands(wire_factory, burns, darks, expected):
    wire = Wire([transfer(100)] * (burns + darks + bool(darks)))
    adapter = connected(wire_factory, wire)
    adapter.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=burns, dark_seconds=1,
                            dark_count=darks, correlation_id="edges")
    adapter.begin_capture()
    adapter._worker.join(2)
    assert adapter._error is None and adapter._stop_error is None
    assert [data.hex() for data in wire.writes] == expected
    assert adapter._frames.qsize() == burns + darks
    adapter.disconnect(correlation_id="done")


@pytest.mark.parametrize("changes", [
    {"pre_seconds": .1}, {"pre_seconds": 64}, {"burn_seconds": .5},
    {"burn_seconds": 1.01}, {"dark_seconds": 1.1}, {"burn_count": 255},
    {"pre_seconds": 10.25}, {"burn_seconds": 2.25}, {"dark_seconds": 2.25},
])
def test_invalid_physical_conditions_send_no_commands(wire_factory, changes):
    wire = Wire([])
    adapter = connected(wire_factory, wire)
    settings = dict(pre_seconds=0, burn_seconds=1, burn_count=2, dark_seconds=1, dark_count=1, correlation_id="invalid")
    with pytest.raises(DeviceError):
        adapter.prepare_capture(**(settings | changes))
    adapter.disconnect(correlation_id="done")
    assert wire.writes == [] and wire.closed


@pytest.mark.parametrize("continuous", [False, True])
def test_truncated_frame_failure_sends_end_and_never_fills_missing_points(wire_factory, continuous):
    wire = Wire([transfer(100)[:123]])
    notices = []
    adapter = connected(wire_factory, wire, on_notice=lambda kind, message, severity, details: notices.append(kind))
    adapter.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=2, dark_seconds=1,
                            dark_count=0, correlation_id="truncated", continuous=continuous)
    adapter.begin_capture()
    adapter._worker.join(4)
    with pytest.raises(DeviceError) as error:
        adapter.next_capture_event()
    assert error.value.code == "serial_frame_incomplete"
    assert error.value.details["actual"] == 123
    with pytest.raises(DeviceError, match="结束指令"):
        adapter.disconnect(correlation_id="done")
    assert wire.closed and wire.writes[-1] == b"\x00"
    assert adapter.diagnostics()["stop_confirmed"] is False
    assert notices == ["command_sent", "communication_fault", "stop_waiting", "command_sent", "stop_unconfirmed"]
    # Releasing a failed port is idempotent; an old missing stop response
    # must not keep reporting that a closed port cannot be disconnected.
    assert adapter.disconnect(correlation_id="already-closed").state.value == "idle"
    assert adapter.session_id is None


def test_cancel_before_countdown_has_no_excitation_command(wire_factory, monkeypatch):
    wire = Wire([])
    adapter = connected(wire_factory, wire)
    monkeypatch.setattr(adapter, "_wait_until", lambda deadline: not adapter._cancel.wait(2))
    adapter.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=2, dark_seconds=1,
                            dark_count=0, countdown_seconds=10, correlation_id="cancel")
    adapter.begin_capture()
    adapter.disconnect(correlation_id="done")
    assert wire.writes == [] and wire.closed


@pytest.fixture
def database(tmp_path):
    db = Database(tmp_path / "serial.sqlite3")
    db.initialize()
    return db


def serial_profile(database):
    return DeviceService(database).create_profile({"name": "真实CCD", "transport": "serial", "port": 12})


def test_stop_during_terminal_publish_rechecks_the_receipt_under_lock(database, monkeypatch):
    service = AcquisitionService(database)
    task_id = service.create_task({"task_kind": "evaporation"})["id"]
    service._fail_task(task_id, "serial_frame_incomplete", "短帧")
    lock = service._task_locks.setdefault(task_id, threading.Lock())
    original_context = service.repository._context
    original_terminal = service._hardware.stop_terminal
    checks = []

    def finish_monitor(*args, **kwargs):
        snapshot = original_context(*args, **kwargs)
        if not checks:
            checks.append(snapshot[0]["status"])
            lock.release()  # Release after the row was read, before a possible bounded wait.
        return snapshot

    def check_receipt(*args, **kwargs):
        assert lock.locked()
        checks.append("receipt")
        return original_terminal(*args, **kwargs)

    monkeypatch.setattr(service.repository, "_context", finish_monitor)
    monkeypatch.setattr(service._hardware, "stop_terminal", check_receipt)
    lock.acquire()
    result = service.stop(task_id)
    assert result["status"] == "failed" and not result.get("stop_confirmed")
    assert checks == ["failed", "receipt"] and not lock.locked()
    with lock, pytest.raises(AcquisitionError) as pending:
        service.stop(task_id)
    assert pending.value.code == "acquisition_task_busy" and checks == ["failed", "receipt"]

    # Even if the lock becomes available immediately, a nonterminal task must not
    # execute the stale stop request after another operation.
    draft = service.create_task({"task_kind": "sample"})["id"]
    lock = service._task_locks.setdefault(draft, threading.Lock())
    checks.clear()
    lock.acquire()
    with pytest.raises(AcquisitionError) as busy:
        service.stop(draft)
    assert busy.value.code == "acquisition_task_busy" and checks == ["draft"]
    assert service.get_task(draft)["status"] == "draft"


def transfer_logs(runtime):
    return [
        row for row in reversed(runtime.service.list_events(category="acquisition"))
        if (row["details"] or {}).get("event_type") == "ccd_transfer"
    ]


def stage_logs(runtime):
    return [row for row in reversed(runtime.service.list_events(category="acquisition"))
            if (row["details"] or {}).get("tick_ns") is not None]


@pytest.mark.parametrize("kind", ["sample", "evaporation"])
def test_real_sample_and_evaporation_save_without_ui_polling_and_without_seed_changes(database, wire_factory, kind):
    profile = serial_profile(database)
    wire = Wire([transfer(100), transfer(300), transfer(65000), transfer(20)])
    wire_factory[0].append(wire)
    runtime = Runtime(AppConfig(data_dir=database.path.parent), database=database)
    service = runtime.acquisition_service()
    task = service.create_task(dict(name="serial", task_kind=kind, device_profile_id=profile["id"],
        ccd_indices=[0], burn_frame_count=2, dark_frame_count=1, pre_excitation_seconds=0, seed=123,
        sampling_period_seconds=1, burn_cycle_seconds=1, dark_cycle_seconds=1))
    service.start(task["id"])
    wait_for(lambda: service.get_task(task["id"])["status"] in {"completed", "failed"})
    result = service.get_task(task["id"])
    assert result["status"] == "completed", result
    frames = service.frames(task["id"], include_points=True)
    assert len(frames) == 3
    assert [frame["points"][0] for frame in frames] == [100, 300, 20]
    assert "simulation_model" not in result["last_event"]["details"]
    band = service.band(result["samples"][0]["id"], include_points=True)[0]
    assert band["mean_points"] == [180.0] * 2048
    wait_for(lambda: wire.closed)
    runtime.messages.close()
    rows = transfer_logs(runtime)
    assert [(row["details"]["phase"], row["details"]["frame_index"]) for row in rows] == [
        ("burn", 0), ("burn", 1), ("dark", 0),
    ]
    for row in rows:
        details = row["details"]
        assert row["severity"] == "info" and details["channel"] == "communication"
        assert details["task_id"] == task["id"] and details["transport"] == "serial"
        assert details["byte_length"] == 24579
        assert details["receive_start_ms"] <= details["receive_end_ms"] <= details["stored_ms"]
        assert "ccds" not in details and "points" not in details
    assert "信号收到" in rows[1]["message"] and "第 2 次" in rows[1]["message"]
    assert "接收空白" in rows[2]["message"] and "空白收到" in rows[2]["message"]
    assert all(row["message"].count("Freq:") == 3 and "转存完成" in row["message"] for row in rows)
    runtime.messages.task(service.get_task(task["id"]), source="acquisition")
    assert transfer_logs(runtime) == rows
    stages = stage_logs(runtime)
    assert [row["details"]["event_type"] for row in stages] == [
        "command_sent", "command_sent", "dark_transition", "command_sent", "measurement_ended",
    ]
    assert [row["details"]["command_hex"] for row in stages if "command_hex" in row["details"]] == [
        payload.hex() for payload in wire.writes
    ]
    assert all(row["details"]["task_id"] == task["id"] and row["details"]["port"] == 12 for row in stages)
    assert "切换至空白采集" in stages[2]["message"]


def test_desktop_exit_endpoint_requires_process_key_and_blocks_new_serial_connections(tmp_path, wire_factory):
    from fastapi.testclient import TestClient
    from backend.config import AppConfig
    from backend.runtime import Runtime
    from backend.main import create_app
    runtime = Runtime(AppConfig(data_dir=tmp_path), process_key="paired-desktop-key")
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.post('/api/v1/devices/prepare-exit').status_code == 403
        profile = serial_profile(runtime.database)
        result = client.post('/api/v1/devices/prepare-exit', headers={'X-GeoSpectrum-Process-Key': 'paired-desktop-key'})
        assert result.status_code == 200 and result.json()['safe_to_exit'] is True
        with pytest.raises(DeviceError) as error:
            runtime.devices_service().connect(profile['id'])
        assert error.value.code == 'device_exit_in_progress'
        assert not wire_factory[1]


def test_desktop_exit_failure_is_reported_and_browser_cannot_invoke_exit(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.config import AppConfig
    from backend.runtime import Runtime
    from backend.main import create_app
    runtime = Runtime(AppConfig(data_dir=tmp_path/'desktop'), process_key="paired-desktop-key")
    with TestClient(create_app(runtime=runtime)) as client:
        device = runtime.devices_service()
        monkeypatch.setattr(device, 'shutdown', lambda: [{'code': 'serial_stop_unconfirmed', 'message': 'no stop response'}])
        result = client.post('/api/v1/devices/prepare-exit', headers={'X-GeoSpectrum-Process-Key': 'paired-desktop-key'})
        assert result.json()['safe_to_exit'] is False
        assert result.json()['errors'][0]['code'] == 'serial_stop_unconfirmed'
        assert runtime.device_exit_gate.is_set()
    with TestClient(create_app(AppConfig(data_dir=tmp_path/'browser'))) as client:
        assert client.post('/api/v1/devices/prepare-exit').status_code == 403


@pytest.mark.parametrize("retry_on_exit", [False, True])
def test_desktop_exit_accepts_complete_alignment_stop_response(tmp_path, wire_factory, retry_on_exit):
    from fastapi.testclient import TestClient
    from backend.main import create_app

    runtime = Runtime(AppConfig(data_dir=tmp_path), process_key="paired-desktop-key")
    end_response = b"\x05" + transfer(0)[1:]
    replies = [b"", end_response] if retry_on_exit else [end_response]
    wire = Wire([transfer(120), transfer(130)[:23960]], stop_replies=replies)
    wire_factory[0].append(wire)
    with TestClient(create_app(runtime=runtime)) as client:
        device = runtime.devices_service()
        device.connect(serial_profile(runtime.database)["id"])
        device.start_debug({})
        device.adapter._worker.join(5)
        assert not device.adapter._worker.is_alive()
        assert device.step_debug()["event"]["ccds"][0]["points"][0] == 120
        with pytest.raises(DeviceError) as fault:
            device.step_debug()
        assert fault.value.code == "serial_frame_incomplete"
        assert device.diagnostics()["stop_confirmed"] is not retry_on_exit

        result = client.post("/api/v1/devices/prepare-exit",
                             headers={"X-GeoSpectrum-Process-Key": "paired-desktop-key"})
        assert result.status_code == 200
        assert result.json()["safe_to_exit"] is True
        assert result.json()["errors"] == []
        assert wire.closed and not wire.stop_replies
        assert wire.writes == [bytes.fromhex("f0000400f0")] + [b"\x00"] * len(replies)


def test_real_dispersion_transition_is_not_saved_as_dark(database, wire_factory):
    profile = serial_profile(database)
    wire = Wire([transfer(700), transfer(65000), transfer(40)])
    wire_factory[0].append(wire)
    runtime = Runtime(AppConfig(data_dir=database.path.parent), database=database)
    service = runtime.dispersion_service()
    task = service.create_task(dict(name="serial dispersion", device_profile_id=profile["id"], ccd_indices=[0],
        frame_count=1, dark_frame_count=1, pre_excitation_seconds=0, sampling_period_seconds=1))
    service.start_task(task["id"])
    wait_for(lambda: service.get_task(task["id"])["status"] in {"completed", "failed"})
    assert service.get_task(task["id"])["status"] == "completed"
    frames = service.frames(task["id"])
    assert [(frame["phase"], frame["points"][0]) for frame in frames] == [("burn", 700), ("dark", 40)]
    wait_for(lambda: wire.closed)
    runtime.messages.close()
    assert [(row["details"]["phase"], row["details"]["frame_index"]) for row in transfer_logs(runtime)] == [
        ("burn", 0), ("dark", 0),
    ]


@pytest.mark.parametrize("kind", ["dispersion", "evaporation", "sample", "preheat"])
@pytest.mark.parametrize("stop_confirmed", [True, False])
def test_short_frame_publishes_failure_after_serial_cleanup(database, wire_factory, monkeypatch, stop_confirmed, kind):
    profile = serial_profile(database)
    short_frame = transfer(250)[:123]
    wire = Wire([transfer(120), short_frame], stop_replies=[transfer(0) if stop_confirmed else b""])
    close_started = threading.Event()
    allow_close = threading.Event()
    close = wire.close

    def delayed_close():
        close_started.set()
        assert allow_close.wait(8)
        close()

    monkeypatch.setattr(wire, "close", delayed_close)
    wire_factory[0].append(wire)
    runtime = Runtime(AppConfig(data_dir=database.path.parent), database=database)
    service = runtime.dispersion_service() if kind == "dispersion" else runtime.acquisition_service()
    payload = dict(name="short frame", device_profile_id=profile["id"], ccd_indices=[0], frame_count=3, dark_frame_count=0)
    if kind != "dispersion":
        payload["task_kind"] = "sample" if kind == "sample" else "evaporation"
    task_id = service.create_task(payload)["id"]
    try:
        if kind == "dispersion":
            service.start_task(task_id)
        elif kind == "preheat":
            task_id = service.preheat(task_id)["id"]
        else:
            service.start(task_id)
        try:
            assert close_started.wait(8)
            assert service.get_task(task_id)["status"] == "burn"
            assert runtime.active_serial_captures()[0]["task_id"] == task_id
        finally:
            allow_close.set()
        wait_for(lambda: service.get_task(task_id)["status"] == "failed")
        assert wire.closed
        assert wire.buffer_requests == ([(64 * 1024, 4096)] if kind == "dispersion" else [])
        assert len(service.frames(task_id)) == 1
        stop = service.stop_task if kind == "dispersion" else service.stop
        if stop_confirmed:
            assert runtime.active_serial_captures() == []
            assert not stop(task_id).get("stop_confirmed")
        else:
            assert runtime.active_serial_captures()[0]["state"] == "stop_unconfirmed"
            if kind == 'evaporation':
                with pytest.raises(AcquisitionError) as blocked:
                    service.retest(task_id, None)
                assert blocked.value.code == 'acquisition_task_busy'
            retry_wire = Wire([], stop_replies=[b"partial", transfer(0)])
            wire_factory[0].append(retry_wire)
            with pytest.raises((AcquisitionError, DispersionError)) as missing:
                stop(task_id)
            assert missing.value.code == "serial_stop_unconfirmed"
            assert runtime.active_serial_captures()[0]["state"] == "stop_unconfirmed"
            assert retry_wire.writes == [b"\x00"]
            assert stop(task_id)["stop_confirmed"] is True
            # The client lost that response. Repeating the stop must not touch the port.
            assert not service.get_task(task_id).get("stop_confirmed")
            replay = stop(task_id)
            assert replay["status"] == "failed" and replay.get("stop_confirmed") is True
            assert retry_wire.writes == [b"\x00", b"\x00"] and retry_wire.closed
            assert wire_factory[1] == [wire, retry_wire]
            assert runtime.active_serial_captures() == []
            if kind == "sample":
                other = service.create_task(payload)["id"]
                assert stop(other)["status"] == "stopped"
                assert not stop(other).get("stop_confirmed")
                dispersion = runtime.dispersion_service()
                same_id = dispersion.create_task(dict(name="other source", device_profile_id=profile["id"]))["id"]
                assert same_id == task_id
                dispersion.stop_task(same_id)
                assert not dispersion.stop_task(same_id).get("stop_confirmed")
                fresh = AcquisitionService(database, ownership=runtime.device_ownership)
                assert not fresh.stop(task_id).get("stop_confirmed")
                assert stop(task_id)["stop_confirmed"] is True
                use, _ = runtime.device_ownership.reserve("alignment", profile, "connecting")
                assert not stop(task_id).get("stop_confirmed")
                runtime.device_ownership.release(use)
                assert not stop(task_id).get("stop_confirmed")
        if kind == 'evaporation':
            opened = list(wire_factory[1])
            draft = service.retest(task_id, None)
            assert draft['status'] == 'draft' and draft['samples'] == [] and wire_factory[1] == opened
            assert service.get_task(task_id)['status'] == 'failed' and len(service.frames(task_id)) == 1
        elif kind == 'preheat':
            with pytest.raises(AcquisitionError) as invalid:
                service.retest(task_id, None)
            assert invalid.value.code == 'acquisition_retest_invalid'
    finally:
        runtime.messages.close()
    fault = next(row for row in stage_logs(runtime) if row["details"]["event_type"] == "communication_fault")
    assert "第 2 次 · 应收 24579 字节，实收 123 字节" in fault["message"]
    details = fault["details"]["error_details"]
    assert (details["frame_index"], details["expected"], details["actual"]) == (1, 24579, 123)
    assert details["receive_start_ms"] <= details["receive_end_ms"]


def test_serial_finalization_failure_after_disconnect_preserves_frame(database, wire_factory, monkeypatch):
    profile = serial_profile(database)
    service = AcquisitionService(database)
    task = service.create_task(dict(name="finalization", task_kind="evaporation", device_profile_id=profile["id"],
                                    ccd_indices=[0], burn_frame_count=1, dark_frame_count=0))
    wire = Wire([transfer(345)])
    wire_factory[0].append(wire)

    def reject_commit(*args, **kwargs):
        assert wire.closed and service._hardware.current() is None
        raise RuntimeError("cannot publish spectrum")

    monkeypatch.setattr(service.repository, "_finalize_sample", reject_commit)
    service.start(task["id"])
    wait_for(lambda: service.get_task(task["id"])["status"] == "failed")
    failed = service.get_task(task["id"])
    assert failed["failure_message"] == "cannot publish spectrum"
    assert not failed["samples"][0]["bands"] and failed["result_sha256"] is None
    assert service.frames(task["id"], include_points=True)[0]["points"][0] == 345


def test_real_repeat_waits_for_manual_start_and_preheat_creates_no_band(database, wire_factory):
    profile = serial_profile(database)
    wires = [Wire([transfer(500)]), Wire([transfer(600)]), Wire([transfer(700)])]
    wire_factory[0].extend(wires)
    service = AcquisitionService(database)
    task = service.create_task(dict(name="repeats", device_profile_id=profile["id"], ccd_indices=[0],
        repeat_count=2, burn_frame_count=1, dark_frame_count=0, pre_excitation_seconds=0))
    warm = service.preheat(task["id"])
    wait_for(lambda: service.get_task(warm["id"])["status"] == "completed")
    assert not service.get_task(warm["id"])["samples"][0]["bands"]
    service.start(task["id"])
    wait_for(lambda: service.get_task(task["id"])["status"] == "between_repeats")
    time.sleep(.1)
    assert len(wire_factory[1]) == 2
    service.start(task["id"])
    wait_for(lambda: service.get_task(task["id"])["status"] == "completed")
    assert len(service.get_task(task["id"])["samples"]) == 2
    assert all(wire.closed for wire in wires)


@pytest.mark.parametrize("kind", ["sample", "evaporation"])
def test_open_failure_cannot_fall_back_to_simulation(database, wire_factory, monkeypatch, kind):
    profile = serial_profile(database)
    def unavailable(**settings):
        raise serial_acq.serial.SerialException("port is occupied")
    service = AcquisitionService(database)
    task = service.create_task({"name": "no hardware", "task_kind": kind, "device_profile_id": profile["id"],
                                "ccd_indices": [0], "burn_frame_count": 1, "dark_frame_count": 0})
    with monkeypatch.context() as blocked:
        blocked.setattr(serial_acq.serial, "Serial", unavailable)
        with pytest.raises(AcquisitionError) as error:
            service.start(task["id"])
    assert error.value.code == "serial_open_failed"
    result = service.get_task(task["id"])
    assert result["status"] == "draft" and result["samples"] == []
    assert result["messages"][-1]["code"] == "serial_open_failed" and not result["started_at"]
    assert service._hardware.current() is None and task["id"] not in service._adapters
    assert not service.frames(task["id"])
    wire = Wire([transfer(321)])
    wire_factory[0].append(wire)
    service.start(task["id"])
    wait_for(lambda: service.get_task(task["id"])["status"] == "completed")
    assert wire.closed and service.frames(task["id"], include_points=True)[0]["points"][0] == 321
    assert len(service.list_tasks()) == 1


def test_real_pause_rejected_and_shutdown_cancels_before_excitation(database, wire_factory, monkeypatch):
    profile = serial_profile(database)
    wire = Wire([])
    wire_factory[0].append(wire)
    monkeypatch.setattr(SerialAcqAdapter, "_wait_until", lambda self, deadline: not self._cancel.wait(2))
    service = AcquisitionService(database)
    task = service.create_task({"name": "shutdown", "device_profile_id": profile["id"], "countdown_seconds": 10})
    service.start(task["id"])
    with pytest.raises(AcquisitionError) as error:
        service.pause(task["id"])
    assert error.value.code == "serial_pause_unsupported"
    service.shutdown()
    assert service.get_task(task["id"])["status"] == "stopped"
    assert wire.closed and not wire.writes


@pytest.mark.parametrize("retry_at_shutdown", [False, True])
def test_corrupt_transfer_preserves_previously_received_frames(database, wire_factory, retry_at_shutdown):
    profile = serial_profile(database)
    broken = bytearray(transfer(100))
    broken[8193] = 5
    end_response = b"\xf9" + transfer(0)[1:]
    wire = Wire([transfer(120), bytes(broken)], stop_replies=[b"" if retry_at_shutdown else end_response])
    wire_factory[0].append(wire)
    runtime = Runtime(AppConfig(data_dir=database.path.parent), database=database)
    service = runtime.acquisition_service()
    task = service.create_task(dict(name="corrupt", device_profile_id=profile["id"], ccd_indices=[0],
        burn_frame_count=3, dark_frame_count=0, pre_excitation_seconds=0))
    service.start(task["id"])
    wait_for(lambda: service.get_task(task["id"])["status"] == "failed")
    assert len(service.frames(task["id"])) == 1
    assert not service.get_task(task["id"])["samples"][0]["bands"]
    wait_for(lambda: wire.closed)
    if retry_at_shutdown:
        fallback = Wire([], stop_replies=[end_response])
        wire_factory[0].append(fallback)
        assert runtime.shutdown() == []
        assert fallback.writes == [b"\x00"] and fallback.closed
    else:
        runtime.messages.close()
    assert wire.writes[-1] == b"\x00"
    assert [row["details"]["frame_index"] for row in transfer_logs(runtime)] == [0]
    notices = stage_logs(runtime)
    stages = {row["details"]["event_type"]: row for row in notices}
    assert stages["communication_fault"]["severity"] == "error"
    assert any(row["details"]["event_type"] == "stop_waiting" and "等待中止" in row["message"] for row in notices)
    if retry_at_shutdown:
        assert "重试停止" in stages["stop_waiting"]["message"]
    assert ("stop_unconfirmed" in stages) == retry_at_shutdown
    assert "中止成功" in stages["stop_confirmed"]["message"]
    assert "measurement_ended" not in stages


def test_serial_session_loss_cannot_replay_or_seed_the_last_real_frame(database, wire_factory):
    profile = serial_profile(database)
    wire_factory[0].append(Wire([transfer(120)]))
    service = AcquisitionService(database)
    task = service.create_task(dict(name="lost", device_profile_id=profile["id"], burn_frame_count=2, dark_frame_count=0))
    with database.write() as db:
        db.execute("UPDATE acquisition_tasks SET status='burn',last_event_json=? WHERE id=?",
                   ('{"event_type":"frame","state":"debugging","ccds":[]}', task["id"]))
    with pytest.raises(AcquisitionError) as error:
        service.step(task["id"])
    assert error.value.code == "acquisition_session_lost"
    assert service.get_task(task["id"])["status"] == "failed"
    assert service.frames(task["id"]) == [] and not wire_factory[1]


def test_serial_single_burn_uses_real_minimum_preheat_clock(serial_wires):
    wire = Wire([transfer(1234)])
    adapter = connected(serial_wires, wire)
    adapter.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=1, dark_seconds=1,
                            dark_count=0, countdown_seconds=.2, correlation_id="clock")
    started = time.monotonic()
    adapter.begin_capture()
    time.sleep(.05)
    assert wire.writes == []
    time.sleep(.25)
    assert wire.writes == [bytes.fromhex("f0000402f0")]
    assert adapter.next_capture_event() is None
    adapter._worker.join(5)
    event = adapter.next_capture_event()
    assert event is not None and event.ccds[0]["points"][0] == 1234
    assert time.monotonic() - started >= 3.4
    adapter.disconnect(correlation_id="done")


@pytest.mark.parametrize("mode", ["capture", "dispersion", "alignment", "connection-test"])
def test_early_receive_modes_keep_the_original_deadline(wire_factory, monkeypatch, mode):
    continuous = mode == "alignment"
    early = mode != "capture"
    wire = Wire([transfer(1500)] * (2 if continuous else 1))
    adapter = connected(wire_factory, wire)
    adapter.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=1, dark_seconds=0,
                            dark_count=0, correlation_id="read-clock", continuous=continuous,
                            connection_test=mode == "connection-test", receive_early=mode == "dispersion")
    deadlines = []
    read_waits = []
    original_read = adapter._read_transfer

    def record_deadline(deadline):
        deadlines.append(deadline)
        return len(deadlines) <= 3

    def record_read(*, extra_wait=0):
        read_waits.append(extra_wait)
        return original_read(extra_wait=extra_wait)

    monkeypatch.setattr(adapter, "_wait_until", record_deadline)
    monkeypatch.setattr(adapter, "_read_transfer", record_read)
    adapter.begin_capture()
    adapter.wait_for_capture_end()

    read_start = deadlines[2] - deadlines[1]
    assert read_start == pytest.approx(.5 if early else .5 + adapter._margin)
    assert len(read_waits) == (2 if continuous else 1)
    assert read_start + read_waits[0] == pytest.approx(.5 + adapter._margin)
    assert wire.buffer_requests == ([(64 * 1024, 4096)] if early else [])
    assert adapter.next_capture_event().ccds[0]["points"][0] == 1500
    assert adapter.diagnostics()["stop_confirmed"] is True
    adapter.disconnect(correlation_id="done")


def test_continuous_alignment_corrects_receive_clock_from_last_complete_transfer(wire_factory, monkeypatch):
    frame_count = 198
    wire = Wire([transfer(1500)] * frame_count, stop_replies=[transfer(0)])
    corrections = []

    def notice(kind, message, severity, details):
        if kind == "clock_corrected":
            corrections.append((details["frame_index"], details["adjustment_ms"]))

    adapter = connected(wire_factory, wire, on_notice=notice)
    deadlines = []
    now = 1000.0
    read_transfer = adapter._read_transfer
    parse = adapter._parse

    def wait_until(deadline):
        nonlocal now
        deadlines.append(deadline)
        now = max(now, deadline)
        return len(deadlines) <= frame_count + 2  # countdown and pre-excitation

    def receive(*, extra_wait=0):
        nonlocal now
        payload = read_transfer(extra_wait=extra_wait)
        now += .650
        return payload

    def parse_after_receive(payload):
        nonlocal now
        now += .008
        return parse(payload)

    monkeypatch.setattr(serial_acq, "time", SimpleNamespace(
        monotonic=lambda: now, perf_counter_ns=lambda: round(now * 1_000_000_000),
    ))
    monkeypatch.setattr(adapter, "_wait_until", wait_until)
    monkeypatch.setattr(adapter, "_read_transfer", receive)
    monkeypatch.setattr(adapter, "_parse", parse_after_receive)
    adapter.start_debug(sample="", seed=0, fault_frame=None, correlation_id="clock")
    adapter.wait_for_capture_end()

    reads = deadlines[2:]
    assert reads[0] == pytest.approx(1003)
    assert reads[96] == pytest.approx(1099)
    # 650 ms measured receive time minus 586 ms wire time and 100 ms lead.
    assert reads[97] - reads[96] == pytest.approx(.964)
    assert reads[196] - reads[97] == pytest.approx(99)
    assert reads[197] - reads[196] == pytest.approx(.964)
    assert corrections == [(96, -36.0), (196, -36.0)]
    frame = adapter.next_capture_event()
    assert frame.frame_index == 197
    assert frame.details["exposure_started_at"] == pytest.approx(reads[197] - 1)
    assert adapter.diagnostics()["stop_confirmed"]
    adapter.disconnect(correlation_id="done")
    assert wire.closed and wire.writes == [bytes.fromhex("f0000400f0"), b"\x00"]


def test_debug_service_serial_is_separate_from_simulator_and_still_creates_no_samples(database, wire_factory, monkeypatch):
    device = DeviceService(database)
    original_profiles = device.profiles()
    profile = serial_profile(database)
    wire = Wire([transfer(1500), transfer(1500)], stop_replies=[transfer(0)])
    wire_factory[0].append(wire)
    device.connect(profile["id"])
    # Let the UI stop between cycles. Deliver the acknowledgement only in
    # response to END, never by consuming an unused measurement frame.
    between_cycles = threading.Event()

    def wait_for_cycle(deadline):
        if not wire.payload:
            between_cycles.set()
            device.adapter._cancel.wait(6)
        return not device.adapter._cancel.is_set()

    monkeypatch.setattr(device.adapter, "_wait_until", wait_for_cycle)
    device.start_debug({})
    assert between_cycles.wait(6)
    frame = wait_for(lambda: (event if (event := device.step_debug()["event"])["ccds"] else None))
    assert frame["details"]["transport"] == "serial"
    assert frame["ccds"][0]["points"][0] == 1500
    assert device.stop_debug()["event"]["details"]["stop_confirmed"]
    assert not wire.stop_replies and not wire.payload
    device.disconnect()
    assert wire.closed and b"\x00" in wire.writes
    assert device.profiles()[0] == original_profiles[0]
    with database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM acquisition_samples").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM spectrum_bands").fetchone()[0] == 0


@pytest.mark.parametrize("action", ["stop_debug", "disconnect"])
def test_alignment_retries_stop_after_a_short_frame(database, wire_factory, action):
    device = DeviceService(database)
    profile = serial_profile(database)
    wire = Wire([transfer(120), transfer(130)[:23960]], stop_replies=[b"", transfer(0)[:31], transfer(0)])
    wire_factory[0].append(wire)
    device.connect(profile["id"])
    device.start_debug({})
    device.adapter._worker.join(5)
    assert not device.adapter._worker.is_alive()
    assert device.step_debug()["event"]["ccds"][0]["points"][0] == 120
    with pytest.raises(DeviceError) as fault:
        device.step_debug()
    assert fault.value.code == "serial_frame_incomplete"
    assert fault.value.details["actual"] == 23960
    assert wire.writes == [bytes.fromhex("f0000400f0"), b"\x00"]

    stop = getattr(device, action)
    with pytest.raises(DeviceError) as unconfirmed:
        stop()
    assert unconfirmed.value.code == "serial_stop_unconfirmed"
    assert unconfirmed.value.details["response_error"]["details"]["actual"] == 31
    assert wire.writes[-2:] == [b"\x00", b"\x00"]
    assert not device.diagnostics()["stop_confirmed"] and not wire.closed
    with pytest.raises(DeviceError):
        device.start_debug({})

    result = stop()
    assert result["event"]["details"]["stop_confirmed"] is True
    assert wire.writes == [bytes.fromhex("f0000400f0"), b"\x00", b"\x00", b"\x00"]
    assert wire.resets[-4:] == ["rx", "tx", "rx", "tx"]
    assert len(wire_factory[1]) == 1
    assert result["diagnostics"]["state"] == ("connected" if action == "stop_debug" else "idle")
    assert wire.closed == (action == "disconnect")
    device.disconnect()
    assert wire.closed and not wire.stop_replies and len(wire.writes) == 4


@pytest.mark.parametrize("kind", ["sample", "dispersion"])
def test_stop_preserves_complete_frames_waiting_for_database_save(database, wire_factory, monkeypatch, kind):
    import backend.modules.acquisition.service as acquisition_module
    import backend.modules.dispersion.service as dispersion_module
    monkeypatch.setattr(acquisition_module, "monitor_capture", lambda *args: None)
    monkeypatch.setattr(dispersion_module, "monitor_capture", lambda *args: None)
    profile = serial_profile(database)
    wire = Wire([transfer(100), transfer(200)])
    wire_factory[0].append(wire)
    if kind == "sample":
        service = AcquisitionService(database)
        task = service.create_task(dict(name="stop queue", device_profile_id=profile["id"], ccd_indices=[0],
            burn_frame_count=2, dark_frame_count=0, pre_excitation_seconds=0))
        service.start(task["id"])
    else:
        service = DispersionService(database)
        task = service.create_task(dict(name="stop queue", device_profile_id=profile["id"], ccd_indices=[0],
            frame_count=2, dark_frame_count=0, pre_excitation_seconds=0, sampling_period_seconds=1))
        service.start_task(task["id"])
    adapter = service._adapters[task["id"]]
    adapter._worker.join(2)
    assert adapter.pending_frames
    assert service.frames(task["id"]) == []
    result = service.stop(task["id"]) if kind == "sample" else service.stop_task(task["id"])
    assert result["status"] == "completed"
    assert len(service.frames(task["id"])) == 2
    assert wire.closed


def test_connection_test_requires_a_valid_ccd_frame_and_closes_every_attempt(database, wire_factory):
    device = DeviceService(database)
    profile = serial_profile(database)
    silent = Wire([])
    wire_factory[0].append(silent)
    with pytest.raises(DeviceError) as rejected:
        device.test_connection(profile['id'])
    assert rejected.value.code == 'device_connection_test_failed'
    assert silent.closed and rejected.value.details['connected'] is False
    assert rejected.value.details['reason'] == 'serial_stop_unconfirmed'
    with pytest.raises(DeviceError) as blocked:
        device.test_connection(profile['id'])
    assert blocked.value.code == 'device_busy'

    failed_stop = Wire([transfer(1500)[:30]])
    wire_factory[0].append(failed_stop)
    assert device.shutdown()[0]['code'] == 'serial_stop_unconfirmed'
    assert failed_stop.closed and failed_stop.writes == [b'\x00']
    assert failed_stop.settings == silent.settings
    assert device.diagnostics()["connection_test_recovery"]["port"] == "COM12"

    finished_stop = Wire([transfer(1500)])
    wire_factory[0].append(finished_stop)
    assert not device.disconnect()['diagnostics']['connected']
    assert finished_stop.closed and finished_stop.writes == [b'\x00']
    assert "connection_test_recovery" not in device.diagnostics()

    valid = Wire([transfer(1500)])
    wire_factory[0].append(valid)
    result = device.test_connection(profile['id'])
    assert result['passed'] and result['instrument_responded']
    assert result['connected'] is False and valid.closed
    assert valid.writes == [bytes([0xF0, 0, 4, 2, 0xF0]), b'\x00']
    assert valid.buffer_requests == [(64 * 1024, 4096)]
    with database.read() as db:
        assert db.execute('SELECT COUNT(*) FROM acquisition_samples').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM spectrum_bands').fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='device.connection_test'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='device.connection_test.failed'").fetchone()[0] == 1


def test_operator_can_release_only_the_matching_stalled_connection_test(tmp_path, wire_factory):
    from fastapi.testclient import TestClient
    from backend.main import create_app

    runtime = Runtime(AppConfig(data_dir=tmp_path))
    with TestClient(create_app(runtime=runtime)) as client:
        profile = serial_profile(runtime.database)
        credentials = {"username": "operator", "password": "correct-horse"}
        assert client.post("/api/v1/auth/bootstrap", json=credentials).status_code == 201
        auth = client.post("/api/v1/auth/login", json=credentials)
        headers = {"Authorization": f"Bearer {auth.json()['access_token']}"}
        test_url = f"/api/v1/devices/profiles/{profile['id']}/connection-test"
        diagnostics_url = "/api/v1/devices/diagnostics"
        disconnect_url = "/api/v1/devices/disconnect"

        wire_factory[0].append(Wire([]))
        assert client.post(test_url, headers=headers).status_code == 409
        recovery = client.get(diagnostics_url, headers=headers).json()["adapter"]["connection_test_recovery"]
        params = {"confirmed_connection_test_id": recovery["id"]}
        assert client.post(disconnect_url, params=params).status_code in {401, 403}
        stale = client.post(disconnect_url, params={"confirmed_connection_test_id": "old-test"}, headers=headers)
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "connection_test_changed"
        assert client.post(test_url, headers=headers).json()["detail"]["code"] == "device_busy"

        confirmed = client.post(disconnect_url, params=params, headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["event"]["details"]["stop_confirmed_by"] == "operator"
        assert client.get(diagnostics_url, headers=headers).json()["ownership"] is None
        assert len(wire_factory[1]) == 1
        assert client.post(disconnect_url, params=params, headers=headers).status_code == 409
        wire_factory[0].append(Wire([transfer(1500)]))
        assert client.post(test_url, headers=headers).json()["passed"]
        with runtime.database.read() as db:
            count = db.execute("SELECT COUNT(*) FROM audit_events WHERE action=?",
                               ("device.connection_test.operator_confirmed_stop",)).fetchone()[0]
        assert count == 1


def test_failed_serial_open_does_not_require_stop_confirmation(database, wire_factory, monkeypatch):
    def port_unavailable(**settings):
        raise serial_acq.serial.SerialException("port not available")

    device = DeviceService(database)
    profile = serial_profile(database)
    with monkeypatch.context() as patch:
        patch.setattr(serial_acq.serial, "Serial", port_unavailable)
        with pytest.raises(DeviceError) as rejected:
            device.test_connection(profile["id"])
    assert rejected.value.details["reason"] == "serial_open_failed"
    assert "connection_test_recovery" not in device.diagnostics()
    wire_factory[0].append(Wire([transfer(1500)]))
    assert device.test_connection(profile["id"])["passed"]


def test_connection_test_refuses_to_interrupt_active_debug(database, wire_factory):
    device = DeviceService(database)
    original = device.profiles()[0]
    device.connect(original['id'])
    device.start_debug({})
    with pytest.raises(DeviceError) as error:
        device.test_connection(serial_profile(database)['id'])
    assert error.value.code == 'device_busy'
    assert device.adapter.diagnostics()['state'] == 'debugging'
    assert not wire_factory[1]
    device.disconnect()
