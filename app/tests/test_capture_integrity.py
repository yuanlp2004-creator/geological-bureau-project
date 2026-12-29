"""Isolation checks for profile, queue and start transactions across capture services."""

import sqlite3

import pytest

from backend.config import AppConfig
from backend.db import Database
from backend.modules.acquisition import AcquisitionError, AcquisitionService
from backend.modules.devices import DeviceError, DeviceService, SerialAcqAdapter
from backend.modules.dispersion import DispersionService
from backend.modules.sample_queues import SampleQueueError, SampleQueueService
from backend.runtime import Runtime


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(SerialAcqAdapter, "_open_port", lambda self: pytest.fail("no real serial access"))
    database = Database(tmp_path / "capture.sqlite3")
    database.initialize()
    return database


def prepare(database, kind, **extra):
    options = dict(name="检查", pre_excitation_seconds=0, dark_frame_count=0, ccd_indices=[0], **extra)
    if kind == "dispersion":
        service = DispersionService(database)
        task = service.create_task(dict(options, frame_count=1))
        return service, task["id"], service.start_task, service.step_task
    service = AcquisitionService(database)
    task = service.create_task(dict(options, task_kind=kind, burn_frame_count=1))
    return service, task["id"], service.start, service.step


@pytest.mark.parametrize("kind", ["sample", "evaporation", "dispersion"])
def test_active_profile_is_protected_and_completed_task_uses_start_parameters(database, kind):
    devices = Runtime(AppConfig(data_dir=database.path.parent), database=database).devices_service()
    service, task, start, step = prepare(database, kind, **({"repeat_count": 2} if kind == "sample" else {}))
    original = start(task)["profile"]
    with pytest.raises(DeviceError) as blocked:
        devices.update_profile(1, {"transport": "serial"})
    assert blocked.value.code == "device_busy" and blocked.value.status_code == 409
    screen = devices.update_profile(1, {"screen_width_mm": 500, "screen_resolution_px": 2240})
    assert screen["screen_width_mm"] == 500
    assert service.get_task(task)["profile"]["screen_resolution_px"] == 2240
    if kind == "sample":
        assert step(task)["status"] == "between_repeats"
        with pytest.raises(DeviceError) as disabled:
            devices.update_profile(1, {"enabled": False})
        assert disabled.value.code == "device_busy"
        start(task)
    assert step(task)["status"] == "completed"
    devices.update_profile(1, {"transport": "serial", "name": "新档案", "port": 8, "mirror": True})
    for saved in (service.get_task(task), service.list_tasks()[0]):
        assert saved["profile"]["transport"] == "simulator"
        assert saved["profile"]["name"] == original["name"]
        assert saved["profile"]["screen_width_mm"] == 500
        assert saved["profile"].get("mirror") == original.get("mirror")
    # Recreate a pre-snapshot record. Only fields on its saved event can be recovered.
    with database.write() as db:
        if kind == "dispersion":
            db.execute("UPDATE dispersion_tasks SET condition_json=json_remove(condition_json, '$._capture_profile') "
                       "WHERE id=?", (task,))
        else:
            db.execute("UPDATE acquisition_tasks SET excitation_condition_json="
                       "json_remove(excitation_condition_json, '$._capture_profile') WHERE id=?", (task,))
    old = service.get_task(task)
    assert old["profile"]["transport"] == old["last_event"]["details"]["transport"] == "simulator"
    assert old["profile"].get("mirror") == original.get("mirror")


def test_unconfigured_services_cannot_skip_capture_checks(database):
    devices = DeviceService(database)
    assert devices.update_profile(1, {"screen_width_mm": 500})["screen_width_mm"] == 500
    with pytest.raises(DeviceError) as blocked:
        devices.update_profile(1, {"transport": "serial"})
    assert blocked.value.code == "device_usage_unavailable"
    assert devices.profile(1)["transport"] == "simulator"
    queues = SampleQueueService(database)
    queue = queues.create("待测", [{"pre_name": "A001", "repeats": 1}], None)
    with pytest.raises(SampleQueueError) as unbound:
        queues.rename(queue["id"], queue["items"][0]["id"], "S2", None)
    assert unbound.value.code == "queue_usage_unavailable"
    assert queues.get(queue["id"]) == queue


@pytest.mark.parametrize("kind", ["sample", "evaporation", "dispersion"])
def test_simulator_audit_failure_releases_adapter_and_keeps_retryable_draft(database, kind, monkeypatch):
    service, task, start, step = prepare(database, kind)
    captured = []

    def reject_start(*args, **kwargs):
        captured.append(service._adapters[task])
        raise sqlite3.IntegrityError("start audit fault")

    with monkeypatch.context() as patch:
        patch.setattr(service.repository, "_audit", reject_start)
        with pytest.raises(sqlite3.IntegrityError, match="start audit fault"):
            start(task)
    draft = service.get_task(task)
    assert draft["status"] == "draft" and not draft["adapter_session_id"] and not draft.get("samples")
    assert captured[0].state.value == "idle" and not captured[0].session_id
    assert not service._adapters and service._hardware.current() is None
    assert not service._hardware.ownership.profile_in_use(1)
    assert start(task)["status"] == "pre_excitation" and step(task)["status"] == "completed"


@pytest.mark.parametrize("automatic", [False, True])
def test_repeat_start_failure_releases_only_the_new_session(database, automatic):
    service, task, start, step = prepare(database, "sample", repeat_count=2)
    start(task)
    previous = step(task)
    assert previous["status"] == "between_repeats" and not service._adapters
    launch = step if automatic else start
    with database.write() as db:
        db.execute("CREATE TRIGGER reject_repeat BEFORE INSERT ON audit_events "
                   "WHEN NEW.action='acquisition.repeat.start' "
                   "BEGIN SELECT RAISE(ABORT, 'repeat audit fault'); END")
    with pytest.raises(sqlite3.IntegrityError, match="repeat audit fault"):
        launch(task)
    assert not service._adapters and not service._hardware.ownership.profile_in_use(1)
    assert service.get_task(task)["samples"] == previous["samples"]
    with database.write() as db:
        db.execute("DROP TRIGGER reject_repeat")
    assert launch(task)["status"] == "pre_excitation"
    assert step(task)["completed_repeats"] == 2


def test_profile_is_verified_again_at_commit_and_draft_cannot_supply_it(database, monkeypatch):
    forged = {"_capture_profile": {"transport": "serial", "port": 1}}
    service, task, start, _ = prepare(database, "sample", excitation_conditions=forged)
    assert service.get_task(task)["profile"]["transport"] == "simulator"
    prepare_adapter = service._start_adapter

    def interleave(*args, **kwargs):
        result = prepare_adapter(*args, **kwargs)
        # Independent writer outside this runtime's in-memory reservations.
        with database.write() as db:
            db.execute("UPDATE device_profiles SET enabled=0 WHERE id=1")
        return result

    monkeypatch.setattr(service, "_start_adapter", interleave)
    with pytest.raises(AcquisitionError) as changed:
        start(task)
    assert changed.value.code == "device_profile_changed"
    assert service.get_task(task)["status"] == "draft" and not service._adapters


def test_historical_profile_cannot_authorize_resuming_a_disabled_device(database):
    service, task, start, step = prepare(database, "sample", repeat_count=2)
    start(task)
    assert step(task)["status"] == "between_repeats"
    # Simulate reopening a database edited by an older release between runs.
    with database.write() as db:
        db.execute("UPDATE device_profiles SET enabled=0 WHERE id=1")
    reopened = AcquisitionService(database)
    with pytest.raises(AcquisitionError) as blocked:
        reopened.start(task)
    assert blocked.value.code == "device_profile_changed"
    assert not reopened._adapters and reopened.get_task(task)["completed_repeats"] == 1


@pytest.mark.parametrize("entry", ["start", "sequence", "preheat", "turn", "missing_event", "old_serial", "mirror", "step"])
def test_old_tasks_cannot_change_instrument_when_reopened(database, monkeypatch, entry):
    if entry == "turn":
        from tests.test_sample_turn_integration import seed
        database, method = seed(database.path.parent)
        service = AcquisitionService(database)
        task = service.create_task(dict(method_id=method, method_version=2))["id"]
        saved = service.start(task, turn_index=0, single_turn=True)
        for _ in range(8):
            if saved["status"] == "paused":
                break
            saved = service.step(task, single_repeat=True)
        assert saved["turns"]["awaiting_turn"] and saved["last_event"] is None
    else:
        service, task, start, step = prepare(database, "sample", repeat_count=2)
        start(task)
        saved = step(task)
        assert saved["status"] == "between_repeats"
    with database.write() as db:
        db.execute("UPDATE acquisition_tasks SET excitation_condition_json="
                   "json_remove(excitation_condition_json, '$._capture_profile') WHERE id=?", (task,))
        if entry == "mirror":
            db.execute("UPDATE device_profiles SET mirror=1-mirror WHERE id=1")
        else:
            if entry != "step":
                db.execute("UPDATE device_profiles SET transport='serial' WHERE id=1")
            if entry == "missing_event":
                db.execute("UPDATE acquisition_tasks SET last_event_json=NULL WHERE id=?", (task,))
            if entry in {"old_serial", "step"}:
                db.execute("UPDATE acquisition_tasks SET last_event_json="
                           "json_set(last_event_json,'$.details.transport','serial') WHERE id=?", (task,))
    existing_ids = [record["id"] for record in service.list_tasks()]
    reopened = AcquisitionService(database)
    monkeypatch.setattr(reopened._hardware, "reserve", lambda *a, **kw: pytest.fail("premature reservation"))
    monkeypatch.setattr(reopened, "_adapter", lambda *a, **kw: pytest.fail("premature connection"))
    with pytest.raises(AcquisitionError) as blocked:
        if entry == "preheat":
            reopened.preheat(task)
        elif entry == "sequence":
            reopened.start_sequence(task, None)
        elif entry == "step":
            reopened.step(task)
        else:
            reopened.start(task)
    assert blocked.value.code == "device_profile_unverified"
    assert not reopened._adapters and not reopened._hardware.current()
    result = reopened.get_task(task)
    assert result["completed_repeats"] == saved["completed_repeats"]
    if entry not in {"turn", "preheat"}:
        assert result["status"] == "failed" and result["failure_code"] == "device_profile_unverified"
        assert result["samples"] == saved["samples"]
    assert [record["id"] for record in reopened.list_tasks()] == existing_ids


def test_old_simulator_repeats_stay_resumable(database):
    service, task, start, step = prepare(database, "sample", repeat_count=2)
    start(task)
    assert step(task)["status"] == "between_repeats"
    with database.write() as db:
        db.execute("UPDATE acquisition_tasks SET excitation_condition_json="
                   "json_remove(excitation_condition_json, '$._capture_profile') WHERE id=?", (task,))
    reopened = AcquisitionService(database)
    assert reopened.start(task)["status"] == "pre_excitation"
    assert reopened.step(task)["completed_repeats"] == 2


def test_queue_name_changes_require_formal_rename_once_capture_starts(database):
    queues = Runtime(AppConfig(data_dir=database.path.parent), database=database).sample_queue_service()
    queue = queues.create("重复样", [{"pre_name": "A001", "repeats": 3}], None)
    qid, item = queue["id"], queue["items"][0]["id"]
    service, task, start, step = prepare(database, "sample", queue_id=qid, queue_item_id=item)
    for repeat in range(3):
        start(task)
        if repeat == 2:
            with pytest.raises(SampleQueueError) as blocked:
                queues.rename(qid, item, "S2", None)
            assert blocked.value.status_code == 409
        result = step(task)
    assert result["status"] == "completed"
    assert all(s["sample_name"] == "A001" for s in result["samples"])
    assert result["sample_name"] == "A001"
    with pytest.raises(SampleQueueError):
        queues.rename(qid, item, "S2", None)
    renamed = service.rename(task, result["samples"][0]["id"], "A002")
    assert all(s["sample_name"] == "A002" for s in renamed["samples"])
    linked = queues.get_item(qid, item)
    assert linked["post_name"] == renamed["sample_name"] == "A002"
    assert linked["spectrum_hash"] == renamed["result_sha256"] == result["result_sha256"]


def test_queue_change_while_adapter_prepares_aborts_before_first_measurement(database, monkeypatch):
    queues = AcquisitionService(database).sample_queues
    queue = queues.create("插队", [{"pre_name": "A001", "repeats": 1}], None)
    qid, item = queue["id"], queue["items"][0]["id"]
    service, task, start, _ = prepare(database, "sample", queue_id=qid, queue_item_id=item)
    prepare_adapter = service._start_adapter

    def interleave(*args, **kwargs):
        result = prepare_adapter(*args, **kwargs)
        queues.rename(qid, item, "S2", None)
        return result

    monkeypatch.setattr(service, "_start_adapter", interleave)
    with pytest.raises(AcquisitionError) as changed:
        start(task)
    assert changed.value.code == "queue_selection_changed"
    assert service.get_task(task)["status"] == "draft" and not service._adapters
