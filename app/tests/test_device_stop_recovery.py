"""Stop retries keep the original COM and reservation without replaying a capture."""
from dataclasses import replace
import json
import threading

import pytest

from backend.config import AppConfig
from backend.modules.acquisition import AcquisitionError
from backend.modules.devices import DeviceError, DeviceService
from backend.modules.devices.serial_acq import monitor_capture
from backend.modules.dispersion import DispersionError
from backend.runtime import Runtime
from tests.test_legacy_serial_acquisition import (
    Wire, connected, database, serial_profile, serial_wires, transfer, wait_for, wire_factory,
)
from tests.test_sample_current_context import client_state, select_context


class LostHandle(Wire):
    lost = False

    def read(self, count):
        self.lost = True
        raise OSError(6, "connection lost")

    def write(self, data):
        if self.lost:
            raise OSError(6, "closed handle")
        return super().write(data)

    def reset_input_buffer(self):
        if self.lost:
            raise OSError(6, "closed handle")
        super().reset_input_buffer()


class StopWire(Wire):
    def reset_input_buffer(self):
        super().reset_input_buffer()
        self.payload.clear()


class IdlePort(Wire):
    def __init__(self, failures):
        super().__init__([])
        self.failures = failures
        self.attempts = 0

    def close(self):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise OSError(6, "close failed")
        super().close()


@pytest.mark.parametrize("kind", ["sample", "evaporation", "dispersion"])
def test_capture_retry_replaces_a_second_lost_handle_without_restarting(database, wire_factory, kind):
    profile = serial_profile(database)
    scripts, opened = wire_factory
    lost, again, recovered = LostHandle([]), LostHandle([]), StopWire([], stop_replies=[transfer(0)])
    scripts.extend([lost, again, recovered])
    runtime = Runtime(AppConfig(data_dir=database.path.parent), database=database)
    try:
        payload = dict(name="lost twice", device_profile_id=profile["id"], ccd_indices=[0], dark_frame_count=0)
        if kind == "dispersion":
            service = runtime.dispersion_service()
            start, stop = service.start_task, service.stop_task
            payload.update(frame_count=3)
        else:
            service = runtime.acquisition_service()
            start, stop = service.start, service.stop
            payload.update(task_kind=kind, burn_frame_count=3)
        task_id = service.create_task(payload)["id"]
        start(task_id)
        wait_for(lambda: service.get_task(task_id)["status"] == "failed")
        assert lost.closed and opened == [lost]
        with pytest.raises((AcquisitionError, DispersionError)) as retry:
            stop(task_id)
        assert retry.value.code == "serial_stop_unconfirmed"
        assert again.closed and opened == [lost, again] and again.writes == [b"\x00"]
        pending = runtime.device_ownership.snapshot()
        assert pending["state"] == "stop_unconfirmed" and pending["task_id"] == task_id
        with pytest.raises(DeviceError):
            runtime.devices_service().test_connection(profile["id"])
        result = stop(task_id)
        assert result["stop_confirmed"] and result["status"] == "failed"
        assert recovered.closed and recovered.writes == [b"\x00"]
        assert opened == [lost, again, recovered] and recovered.settings == again.settings == lost.settings
        assert runtime.device_ownership.snapshot() is None
    finally:
        runtime.messages.close()


def test_late_monitor_cleanup_cannot_close_explicit_stop_retry(wire_factory):
    first = LostHandle([])
    adapter = connected(wire_factory, first)
    adapter.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=1, dark_seconds=0, dark_count=0,
                            correlation_id="capture")
    adapter.begin_capture()
    adapter._worker.join(3)
    failed, resume = threading.Event(), threading.Event()
    monitors = []

    def publish_failure(_message):
        monitors.append(threading.current_thread())
        try:
            adapter.disconnect(correlation_id="failure")
        except DeviceError as exc:
            if exc.code == "serial_stop_unconfirmed":
                failed.set()
                resume.wait(8)

    monitor_capture(adapter, adapter.next_capture_event, publish_failure)
    retry = StopWire([], stop_replies=[b"partial", transfer(0)])
    wire_factory[0].append(retry)
    try:
        assert failed.wait(4) and first.closed
        with pytest.raises(DeviceError) as partial:
            adapter.confirm_stop(correlation_id="retry")
        assert partial.value.code == "serial_stop_unconfirmed"
    finally:
        resume.set()
    monitors[0].join(3)
    assert not monitors[0].is_alive() and not retry.closed and retry.writes == [b"\x00"]
    adapter.confirm_stop(correlation_id="retry")
    adapter.disconnect(correlation_id="done")
    assert retry.closed and retry.writes == [b"\x00", b"\x00"] and wire_factory[1] == [first, retry]


@pytest.mark.parametrize("failures", [1, 2])
def test_idle_alignment_handoff_retries_close_only_once(database, wire_factory, failures):
    service = DeviceService(database)
    profile_id = serial_profile(database)["id"]
    scripts, opened = wire_factory
    idle, probe = IdlePort(failures), Wire([transfer(1)])
    scripts.extend([idle, probe])
    service.connect(profile_id)
    if failures == 1:
        with service.capture_session("sample-acquisition", profile_id, None):
            assert idle.closed and probe.closed and opened == [idle, probe]
    else:
        with pytest.raises(DeviceError) as failure:
            with service.capture_session("sample-acquisition", profile_id, None):
                pytest.fail("probe started without a closed port")
        assert failure.value.code == "serial_stop_unconfirmed"
        pending = service._ownership.snapshot()
        assert pending["owner"] == "alignment" and pending["state"] == "stop_unconfirmed"
        with pytest.raises(DeviceError):
            service.test_connection(profile_id)
        assert not idle.closed and opened == [idle] and not probe.writes
    assert idle.attempts == 2 and not idle.writes
    if not idle.closed:
        service.disconnect()
    assert idle.closed and service._ownership.snapshot() is None


def test_failed_alignment_handoff_can_only_disconnect_the_affected_port(client_state, wire_factory):
    client, _, admin, call, _ = client_state
    select_context(call)
    profile = call("/devices/profiles", {"name": "serial", "transport": "serial", "port": 12})
    call("/devices/current", {"profile_id": profile["id"]}, "PUT")
    scripts, opened = wire_factory
    original, next_port = IdlePort(2), IdlePort(0)
    scripts.extend([original, next_port])
    call("/devices/connect", {"profile_id": profile["id"]})
    response = client.post("/api/v1/acquisitions/sample-sessions", headers=admin, json={"name": "pending"})
    assert response.status_code == 409
    pending = call("/devices/diagnostics")
    release_id = pending["adapter"]["alignment_release_recovery"]["id"]
    assert pending["ownership"]["owner"] == "alignment" and pending["ownership"]["task_id"] is None
    assert response.json()["detail"]["details"]["alignment_release_id"] == release_id
    assert "connection_test_recovery" not in pending["adapter"]
    assert not call("/acquisitions/tasks") and original.attempts == 2
    url = "/api/v1/devices/disconnect"
    params = {"retry_alignment_release_id": release_id}
    assert client.post(url, params={"retry_alignment_release_id": "stale"}, headers=admin).status_code == 409
    assert client.post(url, params={**params, "confirmed_connection_test_id": "other"}, headers=admin).status_code == 409
    assert not original.closed and opened == [original]
    result = client.post(url, params=params, headers=admin)
    assert result.status_code == 200 and result.json()["diagnostics"]["last_alignment_release_id"] == release_id
    assert original.closed and not original.writes and call("/devices/diagnostics")["ownership"] is None
    call("/devices/connect", {"profile_id": profile["id"]})
    assert client.post(url, params=params, headers=admin).status_code == 409
    assert not next_port.closed and not next_port.writes
    call("/devices/disconnect", {})


def test_alignment_io_failure_reopens_only_the_original_port_for_explicit_stop(database, wire_factory):
    service = DeviceService(database)
    profile = serial_profile(database)
    scripts, opened = wire_factory
    lost, still_lost = LostHandle([]), LostHandle([])
    still_lost.lost = True
    # Include a complete stale response. Only bytes after the new stop count.
    resumed = StopWire([transfer(7)], stop_replies=[transfer(0)[:31], transfer(0)])
    scripts.extend([lost, still_lost, resumed])
    service.connect(profile["id"])
    service.start_debug({})
    service.adapter._worker.join(3)
    assert lost.closed and opened == [lost] and lost.writes == [bytes.fromhex("f0000400f0")]
    assert service.diagnostics()["last_error"]["code"] == "serial_stop_unconfirmed"
    assert not service.diagnostics()["connected"]
    with pytest.raises(DeviceError):
        service.connect(service.profiles()[0]["id"])
    with pytest.raises(DeviceError):
        service.select_port("serial", 23, 1)
    with pytest.raises(DeviceError):
        service.update_profile(profile["id"], {"port": 23})
    assert opened == [lost]

    with pytest.raises(DeviceError) as failed:
        service.stop_debug()
    assert failed.value.code == "serial_stop_unconfirmed"
    assert still_lost.closed and opened == [lost, still_lost]
    with pytest.raises(DeviceError) as short:
        service.disconnect()
    assert short.value.details["response_error"]["details"]["actual"] == 31
    assert not service.diagnostics()["stop_confirmed"] and not resumed.closed
    with pytest.raises(DeviceError):
        service.test_connection(profile["id"])
    with pytest.raises(DeviceError):
        service.start_debug({})
    result = service.disconnect()
    assert result["event"]["details"]["stop_confirmed"] is True
    assert result["diagnostics"]["state"] == "idle" and resumed.closed
    assert opened == [lost, still_lost, resumed] and resumed.writes == [b"\x00", b"\x00"]
    assert all(port.settings == lost.settings for port in opened)
    assert lost.settings["port"] == "COM12"
    assert service.connect(service.profiles()[0]["id"])["diagnostics"]["connected"]
    service.disconnect()


def test_mixed_stop_blocks_ownership_until_an_independent_reply(database, wire_factory):
    service = DeviceService(database)
    profile = serial_profile(database)
    damaged = bytearray(transfer(27))
    damaged[8193] = 4
    mixed = transfer(0x1111)[-42:] + transfer(0x2222)[:-42]
    wire = Wire([bytes(damaged)], stop_replies=[mixed, mixed, transfer(0)])
    wire_factory[0].append(wire)
    service.connect(profile["id"])
    service.start_debug({})
    service.adapter._worker.join(4)
    assert service.adapter._error.code == "acq_frame_header_invalid"
    assert not service.diagnostics()["stop_confirmed"]
    with pytest.raises(DeviceError) as failure:
        service.stop_debug()
    assert failure.value.code == "serial_stop_unconfirmed"
    assert failure.value.details["response_error"]["code"] == "serial_stop_boundary"
    assert service._ownership.snapshot()["state"] == "stop_unconfirmed"
    with pytest.raises(DeviceError):
        service.test_connection(profile["id"])
    with pytest.raises(DeviceError):
        service.start_debug({})
    assert not service.diagnostics()["stop_confirmed"]
    assert service.disconnect()["event"]["details"]["stop_confirmed"]
    assert service._ownership.snapshot() is None and wire.closed
    assert wire.writes == [bytes.fromhex("f0000400f0"), b"\x00", b"\x00", b"\x00"]


def test_connected_display_patch_keeps_communication_and_active_port(database, wire_factory):
    service = DeviceService(database)
    profile = serial_profile(database)
    port = Wire([])
    wire_factory[0].append(port)
    service.connect(profile["id"])
    saved = service.update_profile(profile["id"], {
        "baud_rate": profile["baud_rate"], "ccd_indices": profile["ccd_indices"],
        "screen_width_mm": 420, "screen_resolution_px": 1680,
    })
    assert saved["screen_conversion"]["pixels_per_mm"] == 4
    for change in ({"baud_rate": 921600}, {"port": 20}, {"ccd_indices": [0]}, {"enabled": False}):
        with pytest.raises(DeviceError) as busy:
            service.update_profile(profile["id"], {"screen_width_mm": 400, **change})
        assert busy.value.code == "device_busy"
    with pytest.raises(DeviceError) as invalid:
        service.update_profile(profile["id"], {"screen_width_mm": 0})
    assert invalid.value.code == "device_profile_invalid"
    assert service.profile(profile["id"]) == saved
    assert service.diagnostics()["connected"] and not port.closed and not port.writes
    service.disconnect()
    assert port.closed


@pytest.mark.parametrize("owner,endpoint,role", [
    ("sample-acquisition", "acquisitions/sample-sessions", "analyst"),
    ("evaporation-acquisition", "acquisitions/evaporation-sessions", "analyst"),
    ("dispersion", "dispersion/capture-sessions", "method_administrator"),
])
def test_taskless_capture_stop_requires_current_test_initiator_and_permission(
    client_state, wire_factory, owner, endpoint, role,
):
    client, runtime, admin, call, _ = client_state
    select_context(call)
    profile = call("/devices/profiles", {"name": "serial", "transport": "serial", "port": 12})
    call("/devices/current", {"profile_id": profile["id"]}, "PUT")
    roles = {r["name"]: r["id"] for r in call("/roles")}

    def account(name, role_name):
        credentials = {"username": name, "password": "fixture-test-password"}
        call("/users", {**credentials, "role_ids": [roles[role_name]]})
        token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    actor, other = account("initiator", role), account("other", role)
    auditor = account("auditor", "read_only_auditor")
    scripts, opened = wire_factory
    failed = LostHandle([])
    scripts.append(failed)
    tasks_url = "/dispersion/tasks" if owner == "dispersion" else "/acquisitions/tasks"
    before = call(tasks_url)
    response = client.post(f"/api/v1/{endpoint}", headers=actor, json={"name": "failed probe"})
    assert response.status_code == 409 and response.json()["detail"]["details"]["reason"] == "serial_stop_unconfirmed"
    assert call(tasks_url) == before and failed.closed
    diagnostics_url = "/api/v1/devices/diagnostics"
    retry_url = "/api/v1/devices/connection-test/retry-stop"
    disconnect_url = "/api/v1/devices/disconnect"

    def diagnostics(headers):
        return client.get(diagnostics_url, headers=headers).json()

    pending = diagnostics(actor)
    recovery = pending["adapter"]["connection_test_recovery"]
    assert recovery["owner"] == owner and recovery["port"] == "COM12" and recovery["can_retry"]
    assert pending["ownership"]["task_id"] is None and pending["ownership"]["state"] == "stop_unconfirmed"
    assert diagnostics(admin)["adapter"]["connection_test_recovery"]["can_retry"]
    params = {"connection_test_id": recovery["id"]}
    assert client.post(retry_url, params=params).status_code == 401
    for unauthorized in [other, auditor]:
        assert not diagnostics(unauthorized)["adapter"]["connection_test_recovery"]["can_retry"]
        assert client.post(retry_url, params=params, headers=unauthorized).status_code == 403
    assert client.post(retry_url, headers=actor, params={"connection_test_id": "previous"}).status_code == 409
    assert client.post(disconnect_url, headers=actor).status_code == 403
    assert client.post(disconnect_url, headers=actor,
                       params={"confirmed_connection_test_id": recovery["id"]}).status_code == 403
    token = actor["Authorization"].split()[-1]
    session = runtime.auth_service.sessions[token]
    permission = "dispersion.execute" if owner == "dispersion" else "acquisition.execute"
    runtime.auth_service.sessions[token] = replace(session, permissions=session.permissions - {permission})
    assert client.post(retry_url, headers=actor, params=params).status_code == 403
    runtime.auth_service.sessions[token] = session
    assert opened == [failed]

    lost_again = LostHandle([])
    complete = StopWire([], stop_replies=[transfer(0)])
    scripts.extend((lost_again, complete))
    assert client.post(retry_url, headers=actor, params=params).status_code == 409
    assert diagnostics(actor)["adapter"]["connection_test_recovery"] == recovery
    assert call(tasks_url) == before
    result = client.post(retry_url, headers=actor, params=params)
    assert result.status_code == 200, result.text
    assert result.json()["event"]["correlation_id"] == recovery["id"]
    confirmed = diagnostics(actor)
    assert confirmed["ownership"] is None and "connection_test_recovery" not in confirmed["adapter"]
    assert confirmed["adapter"]["last_connection_test_stop"] == {
        "id": recovery["id"], "stop_confirmed_by": "instrument",
    }
    assert client.post(retry_url, headers=actor, params=params).status_code == 409
    assert call(tasks_url) == before and opened == [failed, lost_again, complete]
    for wire in (lost_again, complete):
        assert wire.closed and wire.writes == [b"\x00"] and wire.settings == failed.settings
    with runtime.database.read() as db:
        events = db.execute(
            "SELECT actor_user_id,action,details_json FROM audit_events "
            "WHERE action LIKE 'device.connection_test.retry_stop%' ORDER BY id"
        ).fetchall()
    assert [row["action"] for row in events] == ["device.connection_test.retry_stop.failed",
                                                "device.connection_test.retry_stop"]
    assert all(row["actor_user_id"] == session.user_id and json.loads(row["details_json"])["correlation_id"]
               == recovery["id"] for row in events)
