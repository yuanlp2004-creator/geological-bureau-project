from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from backend import data_location, work_storage
from backend.config import AppConfig
from backend.db import Database
from backend.main import create_app
from backend.upgrade import UpgradeError

ENDPOINT = "/api/v1/settings/data-location"
ADMIN = {"username": "admin", "password": "correct-horse"}


def login(client, credentials=ADMIN):
    token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})


@pytest.fixture
def profile(tmp_path):
    config = AppConfig(data_dir=tmp_path / "original")
    with TestClient(create_app(config)) as client:
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).status_code == 201
    return config


@pytest.mark.parametrize("prior_pending", [False, True])
def test_schedule_commit_failure_restores_previous_selection(profile, tmp_path, monkeypatch, prior_pending):
    db = Database(profile.database_path)
    previous = tmp_path / "previous"
    proposed = tmp_path / "proposed"
    if prior_pending:
        data_location.schedule(db, str(previous), 1)
    before = data_location.location(db)
    connect = db.connect

    def deny_commit():
        connection = connect()
        connection.set_authorizer(
            lambda action, name, *_: sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT" else sqlite3.SQLITE_OK
        )
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(db, "connect", deny_commit)
        with pytest.raises(RuntimeError, match="设置失败"):
            data_location.schedule(db, str(proposed), 1)
    assert data_location.location(db) == before
    with db.write() as connection:
        assert connection.execute("SELECT count(*) FROM audit_events WHERE action='settings.update'").fetchone()[0] == int(prior_pending)
        # SQLite may reuse the rolled-back event ID for an unrelated change.
        connection.execute("INSERT INTO audit_events(action,target_type,details_json,created_at) "
                           "VALUES ('settings.update','settings','{}','later')")
    expected = previous if prior_pending else profile.data_dir
    assert data_location.startup_directory(profile.data_dir) == expected
    assert not proposed.exists()


def test_schedule_after_commit_error_reports_the_committed_cancellation(profile, tmp_path, monkeypatch):
    db = Database(profile.database_path)
    target = tmp_path / "other"
    data_location.schedule(db, str(target), 1)
    write = db.write

    @contextmanager
    def fail_after_commit():
        with write() as connection:
            yield connection
        raise sqlite3.OperationalError("after commit")

    monkeypatch.setattr(db, "write", fail_after_commit)
    assert data_location.schedule(db, str(profile.data_dir), 1) == {"current": str(profile.data_dir)}
    assert data_location.startup_directory(profile.data_dir) == profile.data_dir
    assert not target.exists()


@pytest.mark.parametrize("committed", [False, True])
def test_existing_pending_file_must_match_the_latest_committed_setting(profile, tmp_path, committed):
    db = Database(profile.database_path)
    target = tmp_path / "legacy-request"
    state = {"current": str(profile.data_dir), "pending": str(target)}
    if committed:
        details = {"changed_groups": ["data_location"], "before": {"current": state["current"]}, "after": state}
        with db.write() as connection:
            connection.execute("INSERT INTO audit_events(action,target_type,details_json,created_at) "
                               "VALUES ('settings.update','settings',?,'prior')", (json.dumps(details),))
    data_location._write(profile.data_dir, state)
    assert data_location.startup_directory(profile.data_dir) == (target if committed else profile.data_dir)
    if not committed:
        assert not target.exists()
        assert "未确认" in data_location.location(db)["error"]


@pytest.mark.parametrize("committed", [False, True])
def test_schedule_process_exit_uses_only_committed_change(profile, tmp_path, committed):
    target = tmp_path / "new"
    child = """
from backend import data_location
from backend.db import Database
import os, sys
from pathlib import Path

write = data_location._write
def interrupt(root, state):
    write(root, state)
    os._exit(72)
if sys.argv[3] == 'False':
    data_location._write = interrupt
data_location.schedule(Database(Path(sys.argv[1])), sys.argv[2], 1)
os._exit(72)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(profile.database_path), str(target), str(committed)],
        cwd=Path(__file__).resolve().parents[1], timeout=30,
        env={**os.environ, **{key: str(tmp_path) for key in ("TEMP", "TMP", "TMPDIR", "SPECTRUM_DATA_DIR")}},
    )
    assert result.returncode == 72
    selected = data_location.startup_directory(profile.data_dir)
    assert selected == (target if committed else profile.data_dir)
    assert target.exists() == committed
    with closing(sqlite3.connect(selected / profile.database_path.name)) as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='settings.update'").fetchone()[0] == int(committed)


def test_restart_includes_late_wal_records_and_retains_original(profile, tmp_path):
    target = tmp_path / "新目录" / "谱图与结果"
    original = profile.database_path
    with TestClient(create_app(profile)) as client:
        login(client)
        assert client.get(ENDPOINT).json()["current"] == str(original.parent)
        work = Path(client.get("/api/v1/settings/work-directory").json()["directory"])
        (work / "样品.cdt").write_bytes(b"before")
        response = client.put(ENDPOINT, json={"directory": str(target)})
        assert response.json()["pending"] == str(target)
        assert not target.exists()
        assert client.app.state.runtime.database.path == original
    assert data_location.startup_directory(original.parent, apply_pending=False) == original.parent
    assert not target.exists()
    (work / "批次").mkdir()
    (work / "批次" / "新样品.cmt").write_bytes(b"late")
    with closing(sqlite3.connect(original)) as source:
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("CREATE TABLE probe (frame BLOB)")
        source.execute("INSERT INTO probe VALUES (?)", (b"late-frame",))
        source.commit()
        assert original.with_name(original.name + "-wal").stat().st_size > 0
        with TestClient(create_app(profile)) as client:
            login(client)
            db = client.app.state.runtime.database
            assert db.path == target / original.name
            folder = target / "样品工作文件"
            assert client.get("/api/v1/settings/work-directory").json()["directory"] == str(folder)
            for name in ("样品.cdt", "批次/新样品.cmt"):
                assert (folder / name).read_bytes() == (work / name).read_bytes()
            assert client.get(ENDPOINT).json() == {"current": str(target), "pending": None, "error": None}
            with db.write() as conn:
                assert conn.execute("SELECT frame FROM probe").fetchone()[0] == b"late-frame"
                conn.execute("INSERT INTO probe VALUES (?)", (b"new-frame",))
        assert source.execute("SELECT COUNT(*) FROM probe").fetchone()[0] == 1
    assert data_location.startup_directory(original.parent) == target
    (target / original.name).rename(target / "offline.db")
    with pytest.raises(UpgradeError):
        data_location.startup_directory(original.parent)
    assert not (target / original.name).exists()
    (target / original.name).touch()
    with pytest.raises(UpgradeError):
        data_location.startup_directory(original.parent)


def test_subsequent_switch_uses_latest_database_and_same_launcher(profile, tmp_path):
    second, third = tmp_path / "second", tmp_path / "third"
    with TestClient(create_app(profile)) as client:
        login(client)
        assert client.put(ENDPOINT, json={"directory": str(second)}).is_success
    with TestClient(create_app(profile)) as client:
        login(client)
        db = client.app.state.runtime.database
        assert db.installation_dir == profile.data_dir and db.path.parent == second
        (second / "样品工作文件" / "二次迁移.wdt").write_bytes(b"second")
        with db.write() as connection:
            connection.execute("CREATE TABLE second_only (id INTEGER)")
        assert client.put(ENDPOINT, json={"directory": str(third)}).is_success
    with TestClient(create_app(profile)) as client:
        login(client)
        assert client.get(ENDPOINT).json()["current"] == str(third)
        assert (third / "样品工作文件" / "二次迁移.wdt").read_bytes() == b"second"
        with client.app.state.runtime.database.read() as connection:
            assert connection.execute("SELECT COUNT(*) FROM second_only").fetchone()[0] == 0
        assert client.put(ENDPOINT, json={"directory": str(second)}).status_code == 422
    assert not (second / "data-location.json").exists()


def test_previous_custom_files_and_current_files_stay_with_their_database(profile, tmp_path):
    from tests.test_s16_analysis import _finish, _seed

    old = tmp_path / "旧工作目录"
    old.mkdir()
    target = tmp_path / "新位置"
    with TestClient(create_app(profile)) as client:
        login(client)
        runtime = client.app.state.runtime
        with runtime.database.write() as db:
            db.execute("INSERT INTO app_settings VALUES ('work_files.directory', ?, '2026-12-22')",
                       (json.dumps(str(old)),))
        version, samples = _seed(runtime.database, complete_conditions=True)
        service = runtime.analysis_service()
        run = _finish(service, service.create_run({"method_version_id": version, "acquisition_sample_ids": samples}))
        [strength] = (profile.data_dir / "样品工作文件").glob("*.pdt")
        (old / strength.name).write_bytes(b"same name")
        (old / "个人笔记.txt").write_bytes(b"private")
        (old / "配置.json").write_bytes(b"{}")
        for ext in ("edt", "wdt", "cdt", "cmt", "PDT", "dat", "gsamp", "gint", "gres"):
            (old / f"旧.{ext}").write_bytes(ext.encode())
        assert client.put(ENDPOINT, json={"directory": str(target)}).is_success
    with TestClient(create_app(profile)) as client:
        login(client)
        runtime = client.app.state.runtime
        folder = target / "样品工作文件"
        assert runtime.work_files.default == folder
        assert (folder / strength.name).read_bytes() == strength.read_bytes()
        assert (folder / (strength.stem + " (2).pdt")).read_bytes() == b"same name"
        assert not (folder / "个人笔记.txt").exists() and not (folder / "配置.json").exists()
        for file in old.glob("旧.*"):
            assert (folder / file.name).read_bytes() == file.read_bytes()
        assert client.post("/api/v1/settings/open-work-file", json={
            "purpose": "intensity", "path": str(folder / strength.name)}).json()["run_id"] == run["id"]
        runtime.work_files.save("intensity", run["id"], None, "迁移后")
        assert len(list(folder.glob("*迁移后.pdt"))) == 1
        assert not list(old.glob("*迁移后.pdt")) and not list(strength.parent.glob("*迁移后.pdt"))
        query = "SELECT value_json FROM app_settings WHERE key='work_files.directory'"
        with runtime.database.read() as db:
            assert db.execute(query).fetchone() is None
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with closing(sqlite3.connect(profile.database_path)) as source:
            assert json.loads(source.execute(query).fetchone()[0]) == str(old)


@pytest.mark.parametrize("failure", ["corrupt_file", "file_changed", "pointer", "offline", "space", "folder_moved"])
def test_work_file_failure_cannot_publish_just_the_database(profile, tmp_path, monkeypatch, failure):
    target = tmp_path / "target"
    folder = profile.data_dir / "样品工作文件"
    folder.mkdir()
    sample = folder / "测量.cdt"
    sample.write_bytes(b"original")
    old = tmp_path / "former"
    with TestClient(create_app(profile)) as client:
        login(client)
        if failure == "offline":
            old.mkdir()
            with client.app.state.runtime.database.write() as db:
                db.execute("INSERT INTO app_settings VALUES ('work_files.directory', ?, '2026-12-22')",
                           (json.dumps(str(old)),))
        assert client.put(ENDPOINT, json={"directory": str(target)}).is_success
    if failure == "offline":
        old.rmdir()
    elif failure == "folder_moved":
        sample = folder.rename(profile.data_dir / "已移走") / sample.name
    elif failure == "space":
        free = profile.database_path.stat().st_size + 1
        usage = data_location.shutil.disk_usage(tmp_path)._replace(free=free)
        monkeypatch.setattr(data_location.shutil, "disk_usage", lambda _: usage)
    elif failure == "pointer":
        write = data_location._write

        def reject_switch(root, state):
            if state["current"] == str(target):
                raise OSError("pointer failed")
            write(root, state)
        monkeypatch.setattr(data_location, "_write", reject_switch)
    else:
        copy = work_storage.shutil.copy2

        def corrupt(source, destination):
            copy(source, destination)
            if failure == "corrupt_file":
                destination.write_bytes(b"mismatch")
            else:
                (folder / "新增.dat").write_bytes(b"new")
        monkeypatch.setattr(work_storage.shutil, "copy2", corrupt)
    assert data_location.startup_directory(profile.data_dir) == profile.data_dir
    assert not target.exists() or not any(target.iterdir())
    assert sample.read_bytes() == b"original"
    with TestClient(create_app(profile)) as client:
        login(client)
        status = client.get(ENDPOINT).json()
        assert status["pending"] is None and "切换失败" in status["error"]
        assert client.app.state.runtime.database.path == profile.database_path


def test_invalid_path_cancel_and_read_only_account(profile, tmp_path):
    base, target = profile.data_dir, tmp_path / "empty"
    target.mkdir()
    with TestClient(create_app(profile)) as client:
        login(client)
        for directory in ("relative", str(base / "nested"), str(tmp_path), str(profile.database_path)):
            assert client.put(ENDPOINT, json={"directory": directory}).status_code == 422
        assert client.put(ENDPOINT, json={"directory": str(target)}).json()["pending"] == str(target)
        assert client.put(ENDPOINT, json={"directory": str(base)}).json()["pending"] is None
        role = client.post("/api/v1/roles", json={"name": "Observer", "permission_keys": ["settings.read"]})
        user = {"username": "observer", "password": "correct-horse"}
        assert client.post("/api/v1/users", json={**user, "role_ids": [role.json()["id"]]}).is_success
        login(client, user)
        assert client.get(ENDPOINT).status_code == 200
        assert client.put(ENDPOINT, json={"directory": str(target)}).status_code == 403
    assert data_location.startup_directory(base) == base
    assert not any(target.iterdir())


@pytest.mark.parametrize("failure", ["occupied", "verification", "full"])
def test_failed_switch_keeps_old_profile(profile, tmp_path, monkeypatch, failure):
    target = tmp_path / "other"
    target.mkdir()
    with TestClient(create_app(profile)) as client:
        login(client)
        assert client.put(ENDPOINT, json={"directory": str(target)}).is_success
    if failure == "occupied":
        (target / profile.database_path.name).write_bytes(b"other profile")
    elif failure == "verification":
        def reject(*args):
            raise UpgradeError("invalid copy")
        monkeypatch.setattr(data_location, "copy_verified_database", reject)
    else:
        usage = data_location.shutil.disk_usage(target)._replace(free=0)
        monkeypatch.setattr(data_location.shutil, "disk_usage", lambda _: usage)
    with TestClient(create_app(profile)) as client:
        login(client)
        status = client.get(ENDPOINT).json()
        assert status["current"] == str(profile.data_dir)
        assert status["pending"] is None
        assert "切换失败" in status["error"]
    if failure == "occupied":
        assert (target / profile.database_path.name).read_bytes() == b"other profile"
    else:
        assert not any(target.iterdir())
