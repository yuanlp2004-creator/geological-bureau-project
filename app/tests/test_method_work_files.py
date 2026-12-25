"""Method work files retain history without trusting the source database's publication or IDs."""
import json
import shutil

import pytest

from backend.db import Database, utc_now
from backend.modules.methods import MethodDomainError, MethodService, OpticalCatalog, open_method_file
from backend.schemas.methods import MethodCreate
from tests.test_methods import _create, _publish, method_client
from tests.test_spectral_lines import _create_line, _line


EXPORT = "/api/v1/methods/work-file/export"
OPEN = "/api/v1/settings/open-work-file"


def test_single_method_reopen_and_preserve_changed_source(method_client, tmp_path):
    client, runtime, headers = method_client
    assert client.get(EXPORT).status_code == 401
    assert client.get(EXPORT, headers=headers).status_code == 404
    method = _create(client, headers, "测" * 10)
    mid = method["id"]
    _create_line(client, headers, mid, _line(254))
    published = _publish(client, headers, mid)
    response = client.get(EXPORT, params={"method_id": mid}, headers=headers).raise_for_status()
    assert response.headers["content-disposition"].endswith(".mtd")
    assert response.json()["format"] == "geospectrum-method-v1"
    assert response.json()["scope"] == "method"
    versions = response.json()["methods"][0]["versions"]
    assert len(versions) == published["current_version"]
    assert versions[-1]["state"] == "published"
    path = tmp_path / "测试.MTD"
    path.write_bytes(response.content)
    opened = client.post(OPEN, headers=headers, json={"purpose": "methods", "path": str(path)}).raise_for_status()
    assert opened.json() == {"method_ids": [mid], "created_count": 0, "reused": True}
    changed = client.patch(f"/api/v1/methods/{mid}", headers=headers,
                           json={"conditions": {"sample_repeats": 4}}).raise_for_status().json()
    opened = open_method_file(runtime.database, path, 1)
    assert opened["created_count"] == 1 and "草稿" in opened["warning"]
    copy_id, = opened["method_ids"]
    service = runtime.methods_service()
    copied = service.get(copy_id)
    assert copied["name"] != method["name"] and len(copied["name"].encode("gb18030")) <= 20
    assert copied["current_version"] is None and not copied["is_current"]
    assert copied["version"]["lines"] == published["version"]["lines"]
    assert all(item["state"] == "draft" for item in service.versions(copy_id))
    assert service.get(mid)["version"]["conditions"] == changed["version"]["conditions"]
    assert open_method_file(runtime.database, path, 1)["method_ids"] == [copy_id]
    assert len(service.list()) == 2 and path.read_bytes() == response.content


def _custom_calibration(database, coefficients):
    with database.write() as db:
        catalog = OpticalCatalog(db)
        return catalog.add_calibration("校准", catalog.layout("default")["id"], json.dumps(coefficients), utc_now())


def test_library_rebinds_matching_optics_and_rolls_back_on_mismatch(method_client, tmp_path):
    client, runtime, headers = method_client
    first = _create(client, headers)
    client.post(f"/api/v1/methods/{first['id']}/pause", headers=headers).raise_for_status()
    removed = _create(client, headers, "已删除")
    client.delete(f"/api/v1/methods/{removed['id']}", headers=headers).raise_for_status()
    coefficients = [160, 0.2, 0, 0]
    cid = _custom_calibration(runtime.database, coefficients)
    runtime.methods_service().create(MethodCreate(name="转角", conditions={
        "dispersion_calibration_id": cid,
        "angle_exposures": [dict(angle_deg=17, storage_mode="averaged", start_frame=1, end_frame=20,
                                 dispersion_calibration_id=cid)]}), 1)
    path = tmp_path / "整库.mtd"
    response = client.get(EXPORT, headers=headers).raise_for_status()
    path.write_bytes(response.content)
    assert [item["name"] for item in response.json()["methods"]] == ["测试方法", "转角"]
    target = Database(tmp_path / "other.sqlite3")
    target.initialize()
    assert _custom_calibration(target, [160, 0.3, 0, 0]) == cid
    with pytest.raises(MethodDomainError, match="CCD"):
        open_method_file(target, path, None)
    assert MethodService(target).list() == []
    with target.write() as db:
        db.execute("UPDATE dispersion_calibrations SET name='另一个标定' WHERE id=?", (cid,))
    other = _custom_calibration(target, coefficients)
    assert other != cid
    with pytest.raises(MethodDomainError, match="已归档"):
        open_method_file(target, path, None, archived_calibrations=lambda db: {other})
    assert MethodService(target).list() == []
    opened = open_method_file(target, path, None)
    assert opened["created_count"] == 2
    one, two = [MethodService(target).get(i) for i in opened["method_ids"]]
    assert one["status"] == "paused"
    conditions = two["version"]["conditions"]
    assert conditions["dispersion_calibration_id"] == conditions["angle_exposures"][0]["dispersion_calibration_id"] == other
    assert open_method_file(target, path, None)["reused"]
    with target.read() as db:
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='method.work_file.open'").fetchone()[0] == 2
    assert len(MethodService(target).list()) == 2


def test_method_file_integrity_and_size(method_client, tmp_path, monkeypatch):
    from backend.modules.methods import work_files

    client, runtime, headers = method_client
    mid = _create(client, headers)["id"]
    path = tmp_path / "损坏.mtd"
    archive = client.get(EXPORT, headers=headers).raise_for_status().json()
    archive["methods"][0]["name"] = "修改"
    path.write_text(json.dumps(archive), encoding="utf-8")
    with pytest.raises(MethodDomainError, match="校验"):
        open_method_file(runtime.database, path, 1)
    path.write_bytes(b'{"format":"geospectrum-method-v1","format":"geospectrum-method-v1"}')
    with pytest.raises(MethodDomainError, match="损坏"):
        open_method_file(runtime.database, path, 1)
    monkeypatch.setattr(work_files, "_MAX_BYTES", 8)
    with pytest.raises(MethodDomainError, match="64 MiB"):
        open_method_file(runtime.database, path, 1)
    assert client.get(EXPORT, headers=headers).status_code == 422
    assert [item["id"] for item in runtime.methods_service().list()] == [mid]


def test_legacy_library_round_trip_and_method_permissions(method_client, tmp_path):
    from tests.test_legacy_migration import SOURCE_ROOT, _facts

    client, runtime, headers = method_client
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    for name in ("DIRECT.MTD", "DIRECT.CFG", "DIRECT.OPT"):
        shutil.copy2(SOURCE_ROOT / name, legacy / name)
    before = {p.name: _facts(p) for p in legacy.iterdir()}
    old = {"purpose": "methods", "path": str(legacy / "DIRECT.MTD")}
    assert client.post(OPEN, headers=headers, json=old).json() == {"legacy": True}
    result = client.post("/api/v1/legacy-migration/open-file", headers=headers, json=old).raise_for_status().json()
    assert len(result["method_ids"]) == 3
    path = tmp_path / "library.mtd"
    path.write_bytes(client.get(EXPORT, headers=headers).raise_for_status().content)
    new = {"purpose": "methods", "path": str(path)}
    assert client.post(OPEN, headers=headers, json=new).raise_for_status().json()["reused"]
    removed = result["method_ids"][0]
    method = runtime.methods_service().get(removed)
    client.delete(f"/api/v1/methods/{removed}", headers=headers).raise_for_status()
    for role, perms in (("reader", ["methods.read"]), ("editor", ["methods.write"])):
        created = client.post("/api/v1/roles", headers=headers, json={"name": role, "permission_keys": perms})
        user = {"username": role, "password": "correct-horse"}
        client.post("/api/v1/users", headers=headers, json={**user, "role_ids": [created.json()["id"]]}).raise_for_status()
        auth = client.post("/api/v1/auth/login", json=user).raise_for_status().json()
        access = {"Authorization": "Bearer " + auth["access_token"]}
        assert client.post(OPEN, headers=access, json=old).status_code == 403
        expected = 200 if role == "reader" else 403
        assert client.get(EXPORT, headers=access).status_code == expected
        opened = client.post(OPEN, headers=access, json=new)
        if role == "reader":
            assert opened.status_code == 403
            continue
        assert opened.status_code == 200, opened.text
        assert opened.json()["created_count"] == 1
        copy = runtime.methods_service().get(opened.json()["method_ids"][0])
        assert copy["version"]["lines"] == method["version"]["lines"]
        assert not copy["current_version"] and copy["id"] != removed
        assert client.post(OPEN, headers=access, json=new).json()["reused"]
    assert {p.name: _facts(p) for p in legacy.iterdir()} == before
