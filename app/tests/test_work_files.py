"""Native files through the runtime, HTTP permissions and actual on-disk directories."""
import json
from io import BytesIO
from pathlib import Path
from shutil import copyfile
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend.config import AppConfig
from backend.main import create_app
from backend.modules.acquisition import write_sample
from backend.runtime import Runtime
from tests.seed_analysis_units import seed
from tests.test_data_location import ADMIN, login
from tests.test_s09_result_migration import source_file
from tests.test_s16_analysis import _finish, _seed
from tests.test_sample_turn_integration import finish_repeat, seed as seed_capture


DIRECTORY = "/api/v1/settings/work-directory"
OPEN = "/api/v1/settings/open-work-file"
LEGACY = "/api/v1/legacy-migration/open-file"
RETRY = "/api/v1/settings/retry-work-files"


@pytest.mark.parametrize(("multiple", "suffix"), [(False, ".cdt"), (True, ".cmt")])
def test_capture_commits_samples_before_publishing_and_opens_the_same_ids(tmp_path, multiple, suffix):
    database, method = seed_capture(tmp_path, multiple=multiple)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).is_success
        login(client)
        folder = tmp_path / "样品工作文件"
        assert client.get(DIRECTORY).json()["directory"] == str(folder)
        acquisition = runtime.acquisition_service()
        task = acquisition.create_task({"method_id": method, "sample_name": "A2", "repeat_count": 2})
        first = finish_repeat(acquisition, task["id"])
        assert first["status"] == "between_repeats"
        [path] = folder.iterdir()
        assert path.suffix == suffix and "A2" in path.name
        assert client.post(OPEN, json={"purpose": "spectra", "path": str(path)}).json()["sample_ids"] == [
            first["samples"][0]["id"]]
        done = finish_repeat(acquisition, task["id"])
        assert list(folder.iterdir()) == [path]
        ids = [s["id"] for s in done["samples"]]
        with ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["format"] == "GeoSpectrum.gsamp" and manifest["version"] == 2
            assert [r["capture"]["id"] for r in manifest["records"]] == ids
            assert {r["capture"]["storage_mode"] for r in manifest["records"]} == {
                "full_interval" if multiple else "averaged"}
        purposes = ["spectra", "analysis"] + (["full-time"] if multiple else [])
        for purpose in purposes:
            opened = client.post(OPEN, json={"purpose": purpose, "path": str(path)})
            assert opened.is_success, opened.text
            assert opened.json()["sample_ids"] == ids and opened.json()["task_id"] == task["id"]
        alias = copyfile(path, tmp_path / "previous.gsamp")
        assert client.post(OPEN, json={"purpose": "analysis", "path": str(alias)}).json()["sample_ids"] == ids
        if not multiple:
            rejected = client.post(OPEN, json={"purpose": "full-time", "path": str(alias)})
            assert rejected.status_code == 422 and rejected.json()["detail"]["code"] == "sample_work_file_full_time"
        wrong = copyfile(path, tmp_path / ("wrong.cdt" if multiple else "wrong.cmt"))
        mismatch = client.post(OPEN, json={"purpose": "analysis", "path": str(wrong)})
        assert mismatch.status_code == 422 and mismatch.json()["detail"]["code"] == "sample_work_file_mode"
        damaged = tmp_path / ("damaged" + suffix)
        damaged.write_bytes(path.read_bytes()[:-1])
        assert client.post(OPEN, json={"purpose": "analysis", "path": str(damaged)}).status_code == 422
        legacy = client.post(LEGACY, json={"purpose": "batch-spectra", "path": str(path)})
        assert legacy.status_code == 422 and legacy.json()["detail"]["code"] == "spectrum_work_file"
        scan = client.get("/api/v1/spectrum-migration/sources", params={"root": str(folder)})
        assert scan.json()["candidates"] == []
        assert client.post("/api/v1/analyses/runs", json={"acquisition_sample_ids": ids}).status_code == 201


def test_five_queue_tasks_append_one_cmt_and_export_as_one_batch(tmp_path):
    database, method = seed_capture(tmp_path, multiple=False)
    with database.write() as db:
        db.execute("""INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)
            SELECT method_id,3,'published',json_set(payload_json,
                '$.conditions.angle_exposures[0].storage_mode','full_interval'),'[]',created_at
            FROM method_versions WHERE method_id=? AND version=2""", (method,))
        db.execute("UPDATE methods SET current_version=3 WHERE id=?", (method,))
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).is_success
        login(client)
        service = runtime.acquisition_service()
        names = [f"A{i:03}" for i in range(1, 6)]
        queue = service.sample_queues.create("Queue", [{"pre_name": n, "repeats": 1} for n in names], None)
        folder = runtime.work_files.default
        folder.mkdir(exist_ok=True)
        conflict = folder / "20261229测试.cmt"
        original = b"\x00\x01\x00\x00Standard Jet DB\x00"
        conflict.write_bytes(original)
        task_ids, ids = [], []
        for item in queue["items"]:
            selection = dict(queue_id=queue["id"], queue_item_id=item["id"], sample_name=item["pre_name"], repeat_count=1)
            if not task_ids:
                draft = service.create_task(dict(method_id=method, name="20261229测试", **selection),
                                            check_session_number=True)
            else:
                draft = service.prepare_queued_sample(task_ids[-1], selection, None)
            done = finish_repeat(service, draft["id"])
            assert done["status"] == "completed"
            task_ids.append(done["id"])
            ids.append(done["samples"][0]["id"])
            [path] = set(folder.iterdir()) - {conflict}
            assert path.name == "20261229测试 (2).cmt" and conflict.read_bytes() == original
            response = client.post(OPEN, json={"purpose": "full-time", "path": str(path)})
            assert response.is_success, response.text
            opened = response.json()
            assert opened["sample_ids"] == ids and opened["task_ids"] == task_ids
        group = opened["full_time_source_id"]
        assert group == opened["file_group"] and group.startswith("session:")
        records = client.get("/api/v1/spectra/records", params={"group": group}).json()
        assert [(r["sample_name"], r["sample_no"]) for r in records] == list(zip(names, range(1, 6)))
        selected = client.post("/api/v1/postprocessing/output-sources/full-time/select", json={"source_id": group})
        assert selected.json()["sources"][0]["record_count"] == len(ids)
        result = client.post("/api/v1/postprocessing/full-time/export",
                             json={"source_id": group, "start_frame": 1, "end_frame": 2})
        assert result.is_success, result.text
        book = load_workbook(BytesIO(result.content), read_only=True)
        assert list(book["批次信息"].values)[-5:] == list(zip(range(1, 6), names, task_ids, ids))
        book.close()
        opened = client.post(OPEN, json={"purpose": "analysis", "path": str(path)}).json()
        assert opened["sample_ids"] == ids
        assert client.post("/api/v1/analyses/runs", json={"acquisition_sample_ids": ids}).status_code == 201


def test_upgrade_v1_and_retry_interrupted_replace_without_duplicate(tmp_path, monkeypatch):
    database, method = seed_capture(tmp_path)
    config = AppConfig(data_dir=tmp_path)
    runtime = Runtime(config, database=database)
    service = runtime.acquisition_service()
    draft = service.create_task(dict(method_id=method, name="续测", sample_name="A001", repeat_count=2),
                                check_session_number=True)
    first = finish_repeat(service, draft["id"])
    [path] = runtime.work_files.default.iterdir()
    # Model a previous release's audited single-record work file.
    with database.write() as db:
        db.execute("DELETE FROM app_settings WHERE key GLOB 'work_files.batch.*'")
    write_sample(database, first["samples"][0]["id"], path)
    previous = path.read_bytes()
    with monkeypatch.context() as patch:
        def locked(source, target):
            assert target == path
            raise PermissionError("busy")
        patch.setattr(Path, "replace", locked)
        done = finish_repeat(service, draft["id"])
    assert done["status"] == "completed" and runtime.work_files.status()["failed_count"] == 1
    assert path.read_bytes() == previous and list(path.parent.iterdir()) == [path]
    restarted = Runtime(config, database=database).work_files
    assert restarted.retry(None)["failed_count"] == 0
    ids = [row["id"] for row in done["samples"]]
    restarted.save("sample", ids[-1], None)
    assert list(path.parent.iterdir()) == [path] and not restarted.status()["last_error"]
    assert restarted.open(str(path), "analysis", None, {"analysis.execute"})["sample_ids"] == ids
    path.write_bytes(b"unrelated file")
    restarted.save("sample", ids[-1], None)
    assert path.read_bytes() == b"unrelated file" and restarted.status()["failed_count"] == 1


def test_retry_excludes_only_discarded_capture_and_keeps_the_other_file(tmp_path):
    database, method = seed_capture(tmp_path, multiple=False)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).is_success
        login(client)
        default = Path(client.get(DIRECTORY).json()["directory"])
        default.rmdir()
        default.write_bytes(b"blocked")
        acquisition = runtime.acquisition_service()
        tasks = [acquisition.create_task({"method_id": method, "sample_name": name, "repeat_count": 1})
                 for name in ("Discard", "Keep")]
        for task in tasks:
            assert finish_repeat(acquisition, task["id"])["status"] == "completed"
        assert client.get(DIRECTORY).json()["failed_count"] == 2
        assert client.delete(f"/api/v1/acquisitions/tasks/{tasks[0]['id']}").status_code == 204
        assert client.get(DIRECTORY).json()["failed_count"] == 1
        default.unlink()
        for _ in range(2):
            assert client.post(RETRY).json()["failed_count"] == 0
        [saved] = default.glob("*.cdt")
        assert "Keep" in saved.name
        with database.read() as db:
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='work_file.failed'").fetchone()[0] == 2
            assert not db.execute("SELECT 1 FROM app_settings WHERE key GLOB 'work_files.failed.*'").fetchone()
        # Lack of positive disposal evidence must not erase a pending entry.
        runtime.work_files.save("sample", 987654, None)
        assert client.post(RETRY).json()["failed_count"] == 1


def test_auto_save_retry_after_restart_and_no_overwrite(tmp_path):
    config = AppConfig(data_dir=tmp_path / "db")
    folder = tmp_path / "工作目录"
    with TestClient(create_app(config)) as client:
        assert client.get(DIRECTORY).status_code == 401
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).is_success
        login(client)
        runtime = client.app.state.runtime
        version, samples = _seed(runtime.database, complete_conditions=True)
        default = Path(client.get(DIRECTORY).json()["directory"])
        assert default.is_dir()
        assert client.put(DIRECTORY, json={"directory": "relative"}).status_code == 422
        assert client.put(DIRECTORY, json={"directory": str(config.database_path)}).status_code == 422
        assert client.put(DIRECTORY, json={"directory": str(folder)}).status_code == 422
        assert not folder.exists()
        assert default == config.data_dir / "样品工作文件"
        assert client.get("/api/v1/settings/data-location").json()["pending"] is None
        default.rmdir()
        default.write_bytes(b"blocked")  # The subfolder cannot be created, but the DB remains online.
        service = runtime.analysis_service()
        run = _finish(service, service.create_run({"method_version_id": version, "acquisition_sample_ids": samples}))
        assert run["status"] == "completed"
        status = client.get(DIRECTORY).json()
        assert status["failed_count"] == 1 and status["last_error"]
        assert default.read_bytes() == b"blocked"
    with TestClient(create_app(config)) as client:
        login(client)
        assert client.get(DIRECTORY).json()["failed_count"] == 1
        default.unlink()
        folder = default
        assert client.post(RETRY).json()["failed_count"] == 0
        [path] = folder.glob("*.pdt")
        original = path.read_bytes()
        assert client.post(OPEN, json={"path": str(path), "purpose": "intensity"}).json()["run_id"] == run["id"]
        assert client.post(OPEN, json={"path": str(path), "purpose": "reports"}).status_code == 422
        runtime = client.app.state.runtime
        runtime.work_files.save("intensity", run["id"], None, run["name"])
        assert sorted(folder.glob("*.pdt")) == sorted([path, path.with_stem(path.stem + " (2)")])
        assert path.read_bytes() == original
        assert not list(folder.glob("*.tmp"))
        assert client.put(DIRECTORY, json={"directory": ""}).json()["directory"] == str(default)
        assert path.read_bytes() == original
        with runtime.database.read() as db:
            actions = [r[0] for r in db.execute("SELECT action FROM audit_events WHERE action LIKE 'work_file.%' ORDER BY id")]
        assert actions == ["work_file.failed", "work_file.save", "work_file.open", "work_file.save"]


def test_native_flow_selects_correct_sources_and_checks_permissions(tmp_path):
    seed(tmp_path)
    config = AppConfig(data_dir=tmp_path)
    with TestClient(create_app(config)) as client:
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).is_success
        login(client)
        runtime = client.app.state.runtime
        folder = Path(client.get(DIRECTORY).json()["directory"])
        [result] = folder.glob("*.dat")
        runtime.work_files.save("intensity", 1, None)
        [strength] = folder.glob("*.pdt")
        assert json.loads(result.read_bytes())["format"] == "geospectrum-result-v1"
        assert json.loads(strength.read_bytes())["format"] == "geospectrum-intensity-v1"
        for native in (strength, result):
            legacy = client.post(LEGACY, json={"purpose": "batch-results", "path": str(native)})
            assert legacy.status_code == 400 and legacy.json()["detail"]["code"] == "result_work_file"
        opened = client.post(OPEN, json={"purpose": "recalculate", "path": str(strength)}).json()
        assert opened["curve_snapshot_ids"] == [1]
        assert client.post(OPEN, json={"purpose": "reports", "path": str(result)}).json()["source_id"] == "1"
        for alias in ("previous.gint", "previous.json", "mixed.PdT"):
            path = copyfile(strength, tmp_path / alias)
            assert client.post(OPEN, json={"purpose": "recalculate", "path": str(path)}).json() == opened
        path = copyfile(result, tmp_path / "previous.gres")
        assert client.post(OPEN, json={"purpose": "reports", "path": str(path)}).json()["source_id"] == "1"
        for data in (result.read_bytes(), strength.read_bytes()[:-1], b"unknown"):
            damaged = tmp_path / "damaged.pdt"
            damaged.write_bytes(data)
            assert client.post(OPEN, json={"purpose": "intensity", "path": str(damaged)}).status_code == 422
        focus = client.get("/api/v1/postprocessing/recalculation-options", params={"limit": 1, "focus_run": 1})
        assert [row["id"] for row in focus.json()["sources"]] == opened["source_record_ids"]
        missing = client.get("/api/v1/postprocessing/recalculation-options", params={"focus_run": 9999})
        assert missing.status_code == 409
        payload = {key: opened[key] for key in ("source_record_ids", "method_version_id", "calculation_profile",
                                                 "curve_snapshot_ids")}
        response = client.post("/api/v1/postprocessing/recalculations", json={**payload, "intensity_run_id": 1})
        assert response.is_success and response.json()["status"] == "completed", response.text
        assert [strength] == list(folder.glob("*.pdt"))
        role = client.post("/api/v1/roles", json={"name": "只读报告", "permission_keys": ["reports.read"]})
        user = {"username": "observer", "password": "correct-horse"}
        assert client.post("/api/v1/users", json={**user, "role_ids": [role.json()["id"]]}).is_success
        login(client, user)
        assert client.put(DIRECTORY, json={"directory": ""}).status_code == 403
        assert client.post(RETRY).status_code == 403
        for purpose in ("reports", "recalculate", "intensity", "analysis"):
            assert client.post(OPEN, json={"purpose": purpose, "path": str(result)}).status_code == 403


def test_same_pdt_name_keeps_native_and_legacy_permissions_separate(tmp_path):
    seed(tmp_path)
    with TestClient(create_app(AppConfig(data_dir=tmp_path))) as client:
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).is_success
        login(client)
        runtime = client.app.state.runtime
        runtime.work_files.save("intensity", 1, None)
        [native] = runtime.work_files.default.glob("*.pdt")
        legacy = copyfile(source_file("pdt"), tmp_path / native.name)
        candidates = client.get("/api/v1/result-migration/sources", params={"root": str(tmp_path)}).json()["candidates"]
        assert [Path(candidate["path"]) for candidate in candidates] == [legacy]
        for name, permissions in [("native", ["analysis.read"]),
                                  ("legacy", ["result-migration.write", "postprocessing.export"])]:
            login(client)
            role = client.post("/api/v1/roles", json={"name": name, "permission_keys": permissions})
            user = {"username": name, "password": "correct-horse"}
            assert client.post("/api/v1/users", json={**user, "role_ids": [role.json()["id"]]}).is_success
            login(client, user)
            allowed, forbidden = (native, legacy) if name == "native" else (legacy, native)
            response = client.post(OPEN, json={"purpose": "intensity", "path": str(allowed)})
            assert response.is_success, response.text
            if name == "native":
                assert response.json()["run_id"] == 1
            else:
                assert response.json() == {"legacy": True}
            assert client.post(OPEN, json={"purpose": "intensity", "path": str(forbidden)}).status_code == 403


if __name__ == "__main__":
    import sys

    root = Path(sys.argv[1])
    seed(root)
    runtime = Runtime(AppConfig(data_dir=root))
    runtime.work_files.save("intensity", 1, None)
    for sample_id in (1, 4):
        runtime.work_files.save("sample", sample_id, None)
    # Give the browser a different full-time task with two repeats to distinguish
    # the selected file from the first row and from the previously viewed batch.
    with runtime.database.write() as db:
        db.execute("""INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)
            SELECT method_id,2,'published',json_set(payload_json,
                '$.conditions.angle_exposures[0].storage_mode','full_interval',
                '$.conditions.frame_count',2,'$.conditions.angle_exposures[0].end_frame',2,
                '$.conditions.pre_excitation_seconds',0,'$.conditions.sampling_period_seconds',0.01),
                '[]',created_at FROM method_versions WHERE method_id=1 AND version=1""")
        db.execute("UPDATE methods SET current_version=2 WHERE id=1")
    acquisition = runtime.acquisition_service()
    task = acquisition.create_task({"method_id": 1, "sample_name": "CMT-TEST", "repeat_count": 2})
    assert task["storage_mode"] == "full_interval"
    assert finish_repeat(acquisition, task["id"])["status"] == "between_repeats"
    assert finish_repeat(acquisition, task["id"])["status"] == "completed"
    status = runtime.work_files.status()
    assert not status["last_error"], status
