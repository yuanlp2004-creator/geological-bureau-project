from __future__ import annotations

import base64
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.main import create_app
from backend.runtime import Runtime


@contextmanager
def desktop(data: Path, key: str, startup: Path | None = None, *, provision: bool = False):
    runtime = Runtime(AppConfig(data_dir=data, startup_dir=startup or data,
                                provision_desktop_admin=provision), process_key=key)
    with TestClient(create_app(runtime=runtime)) as client:
        client.headers.update({"X-GeoSpectrum-Process-Key": key})
        yield client, runtime


def bearer(result):
    return {"Authorization": f"Bearer {result['access_token']}"}


def test_desktop_builtin_administrator_is_real_visible_and_desktop_only(tmp_path, monkeypatch):
    fixed = {"username": "spectrum", "password": "spectrum"}
    monkeypatch.setattr("backend.api.auth.is_local_administrator", lambda: True)
    with desktop(tmp_path, "key", provision=True) as (client, runtime):
        assert client.get("/api/v1/auth/status").json()["bootstrapped"]
        assert client.post("/api/v1/auth/login", json={**fixed, "password": "Spectrum"}).status_code == 401
        assert client.post("/api/v1/auth/login", json={"username": "1", "password": "123456"}).status_code == 422
        login = client.post("/api/v1/auth/login", json={**fixed, "remember_desktop": True}).raise_for_status().json()
        assert login["user"]["roles"] == ["system_administrator"]
        headers = bearer(login)
        account, = client.get("/api/v1/users", headers=headers).raise_for_status().json()
        assert account["built_in"] and account["username"] == "spectrum"
        for change in ({"enabled": False}, {"role_ids": []}):
            assert client.patch(f"/api/v1/users/{account['id']}", headers=headers, json=change).status_code == 409
        assert client.post("/api/v1/auth/reset-admin", json={"username": "other", "password": "another-pass"}).status_code == 409
        assert client.post("/api/v1/users", headers=headers, json={"username": "weak", "password": "123456",
                                                                  "role_ids": account["role_ids"]}).status_code == 422
        assert client.post("/api/v1/auth/bootstrap", json={"username": "other", "password": "another-pass"}).status_code == 409
        with runtime.database.read() as db:
            saved_hash = db.execute("SELECT password_hash FROM users").fetchone()[0]
            assert saved_hash.startswith("$argon2id$")
            assert not any("password" in r[0] or saved_hash in r[0] for r in db.execute("SELECT details_json FROM audit_events"))
    with desktop(tmp_path, "", provision=True) as (client, _):
        assert client.post("/api/v1/auth/login", json=fixed).status_code == 401
    with desktop(tmp_path, "restart", provision=True) as (client, runtime):
        ticket = {"desktop_ticket": login["desktop_ticket"]}
        assert client.post("/api/v1/auth/resume", json=ticket).raise_for_status().json()["user"] == login["user"]
        with runtime.database.read() as db:
            assert db.execute("SELECT count(*) FROM users").fetchone()[0] == 1
            assert db.execute("SELECT password_hash FROM users").fetchone()[0] == saved_hash
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='user.create'").fetchone()[0] == 1


def test_desktop_adds_administrator_without_changing_personal_credentials(tmp_path, monkeypatch):
    prior = {"username": "1", "password": "personal-pass"}
    monkeypatch.setattr("backend.api.auth.is_local_administrator", lambda: True)
    with desktop(tmp_path, "old") as (client, _):
        client.post("/api/v1/auth/bootstrap", json=prior).raise_for_status()
        original = client.post("/api/v1/auth/login", json=prior).raise_for_status().json()["user"]
    with desktop(tmp_path, "new", provision=True) as (client, _):
        assert client.post("/api/v1/auth/login", json=prior).raise_for_status().json()["user"] == original
        updated = {"username": "personal", "password": "changed-pass"}
        result = client.post("/api/v1/auth/reset-admin", json=updated).raise_for_status().json()
        assert result["id"] == original["id"]
        client.post("/api/v1/auth/login", json=updated).raise_for_status()
        fixed = client.post("/api/v1/auth/login", json={"username": "spectrum", "password": "spectrum"}).raise_for_status().json()
        assert fixed["user"]["id"] != original["id"]


def test_existing_username_spectrum_is_never_promoted_or_replaced(tmp_path):
    prior = {"username": "spectrum", "password": "viewer-pass"}
    admin = {"username": "operator", "password": "personal-pass"}
    with desktop(tmp_path, "old") as (client, _):
        client.post("/api/v1/auth/bootstrap", json=admin).raise_for_status()
        headers = bearer(client.post("/api/v1/auth/login", json=admin).raise_for_status().json())
        roles = client.get("/api/v1/roles", headers=headers).raise_for_status().json()
        viewer = next(r["id"] for r in roles if r["name"] == "read_only_auditor")
        user = client.post("/api/v1/users", headers=headers, json={**prior, "role_ids": [viewer]}).raise_for_status().json()
    with desktop(tmp_path, "new", provision=True) as (client, _):
        fixed = {"username": "spectrum", "password": "spectrum"}
        assert client.post("/api/v1/auth/login", json=fixed).status_code == 401
        login = client.post("/api/v1/auth/login", json=prior).raise_for_status().json()
        assert login["user"]["id"] == user["id"] and login["user"]["roles"] == ["read_only_auditor"]
        headers = bearer(client.post("/api/v1/auth/login", json=admin).raise_for_status().json())
        accounts = client.get("/api/v1/users", headers=headers).raise_for_status().json()
        assert len(accounts) == 2 and all(not u["built_in"] for u in accounts)
        client.patch(f"/api/v1/users/{user['id']}", headers=headers, json={"enabled": False}).raise_for_status()
    with desktop(tmp_path, "restart", provision=True) as (client, _):
        for creds in (fixed, prior):
            assert client.post("/api/v1/auth/login", json=creds).status_code == 401


def test_previous_builtin_is_rotated_once_in_place_and_ticket_revoked(tmp_path):
    old = {"username": "1", "password": "old-password"}
    with desktop(tmp_path, "old") as (client, runtime):
        client.post("/api/v1/auth/bootstrap", json=old).raise_for_status()
        login = client.post("/api/v1/auth/login", json={**old, "remember_desktop": True}).raise_for_status().json()
        uid = login["user"]["id"]
        with runtime.database.write() as db:
            db.execute("INSERT INTO app_metadata(key,value,updated_at) VALUES ('auth.builtin_administrator_id',?,'old')",
                       (str(uid),))
    for key in ("upgrade", "restart"):
        with desktop(tmp_path, key, provision=True) as (client, runtime):
            assert client.post("/api/v1/auth/resume", json={"desktop_ticket": login["desktop_ticket"]}).status_code == 401
            assert client.post("/api/v1/auth/login", json=old).status_code == 401
            new = client.post("/api/v1/auth/login", json={"username": "spectrum", "password": "spectrum"}).raise_for_status().json()
            assert new["user"] == {**login["user"], "username": "spectrum"}
            with runtime.database.read() as db:
                assert db.execute("SELECT count(*) FROM users").fetchone()[0] == 1
                assert not db.execute("SELECT 1 FROM app_metadata WHERE key=?", (f"auth.desktop_login.{uid}",)).fetchone()
                assert db.execute("SELECT count(*) FROM audit_events WHERE action='user.update'").fetchone()[0] == 1


def test_previous_builtin_conflict_preserves_personal_spectrum_and_rejects_legacy_ticket(tmp_path):
    old = {"username": "1", "password": "old-password"}
    personal = {"username": "spectrum", "password": "viewer-pass"}
    with desktop(tmp_path, "old") as (client, runtime):
        client.post("/api/v1/auth/bootstrap", json=old).raise_for_status()
        login = client.post("/api/v1/auth/login", json={**old, "remember_desktop": True}).raise_for_status().json()
        headers = bearer(login)
        roles = client.get("/api/v1/roles", headers=headers).raise_for_status().json()
        viewer = next(r["id"] for r in roles if r["name"] == "read_only_auditor")
        client.post("/api/v1/users", headers=headers, json={**personal, "role_ids": [viewer]}).raise_for_status()
        with runtime.database.write() as db:
            db.execute("INSERT INTO app_metadata(key,value,updated_at) VALUES ('auth.builtin_administrator_id',?,'old')",
                       (str(login["user"]["id"]),))
    with desktop(tmp_path, "upgrade", provision=True) as (client, _):
        assert client.post("/api/v1/auth/resume", json={"desktop_ticket": login["desktop_ticket"]}).status_code == 401
        assert client.post("/api/v1/auth/login", json=old).status_code == 401
        assert client.post("/api/v1/auth/login", json={**personal, "password": "spectrum"}).status_code == 401
        user = client.post("/api/v1/auth/login", json=personal).raise_for_status().json()["user"]
        assert user["roles"] == ["read_only_auditor"]


def test_system_admin_can_reset_personal_account_and_revoke_only_its_sessions(tmp_path):
    fixed = {"username": "spectrum", "password": "spectrum"}
    original = {"username": "operator", "password": "original-pass"}
    new = {**original, "password": "replacement-pass"}
    with desktop(tmp_path, "paired", provision=True) as (client, runtime):
        admin = client.post("/api/v1/auth/login", json=fixed).raise_for_status().json()
        headers = bearer(admin)
        roles = client.get("/api/v1/roles", headers=headers).json()
        role = next(row["id"] for row in roles if row["name"] == "analyst")
        account = client.post("/api/v1/users", headers=headers, json={**original, "role_ids": [role]}).raise_for_status().json()
        url = f"/api/v1/users/{account['id']}/reset-password"
        first = client.post("/api/v1/auth/login", json=original).raise_for_status().json()
        saved = client.post("/api/v1/auth/login", json={**original, "remember_desktop": True}).raise_for_status().json()
        body = {"password": new["password"]}
        assert client.post(url, json=body).status_code == 401
        assert client.post(url, headers=bearer(first), json=body).status_code == 403
        assert client.post(f"/api/v1/users/{admin['user']['id']}/reset-password", headers=headers, json=body).status_code == 409
        assert client.post("/api/v1/users/999999/reset-password", headers=headers, json=body).status_code == 404
        for secret, code in (("Z7v!3ke", "string_too_short"), ("x" * 201, "string_too_long")):
            invalid = client.post(url, headers=headers, json={"password": secret})
            assert invalid.status_code == 422 and secret not in invalid.text
            assert invalid.json()["detail"]["errors"] == [{"field": "password", "code": code}]
        assert client.get("/api/v1/auth/me", headers=bearer(first)).status_code == 200
        result = client.post(url, headers=headers, json=body).raise_for_status()
        assert result.json() == {"id": account["id"], "updated": True}
        for previous in (first, saved):
            assert client.get("/api/v1/auth/me", headers=bearer(previous)).status_code == 401
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
        assert client.post("/api/v1/auth/login", json=original).status_code == 401
        assert client.post("/api/v1/auth/login", json=new).raise_for_status().json()["user"] == first["user"]
        with runtime.database.read() as db:
            event, = db.execute("SELECT * FROM audit_events WHERE action='user.password.reset'").fetchall()
            assert event["actor_user_id"] == admin["user"]["id"]
            assert str(event["target_id"]) == str(account["id"]) and json.loads(event["details_json"]) == {}
            assert not db.execute("SELECT 1 FROM app_metadata WHERE key=?", (f"auth.desktop_login.{account['id']}",)).fetchone()
        for path in ("/api/v1/users", "/api/v1/audit"):
            response = client.get(path, headers=headers).raise_for_status().text
            assert new["password"] not in response and "$argon2id$" not in response
    with desktop(tmp_path, "restart", provision=True) as (client, _):
        assert client.post("/api/v1/auth/resume", json={"desktop_ticket": saved["desktop_ticket"]}).status_code == 401
        headers = bearer(client.post("/api/v1/auth/login", json=fixed).raise_for_status().json())
        user_url = f"/api/v1/users/{account['id']}"
        client.patch(user_url, headers=headers, json={"enabled": False}).raise_for_status()
        client.post(url, headers=headers, json={"password": "disabled-pass"}).raise_for_status()
        disabled = {**original, "password": "disabled-pass"}
        assert client.post("/api/v1/auth/login", json=disabled).status_code == 401
        client.patch(user_url, headers=headers, json={"enabled": True}).raise_for_status()
        assert client.post("/api/v1/auth/login", json=disabled).raise_for_status().json()["user"] == first["user"]


def test_delegated_account_writer_cannot_reset_and_personal_admin_can_reset_self(tmp_path):
    original = {"username": "personal", "password": "original-pass"}
    with desktop(tmp_path, "paired") as (client, _):
        client.post("/api/v1/auth/bootstrap", json=original).raise_for_status()
        admin = client.post("/api/v1/auth/login", json=original).raise_for_status().json()
        headers = bearer(admin)
        role = client.post("/api/v1/roles", headers=headers,
                           json={"name": "delegated", "permission_keys": ["users.write"]}).raise_for_status().json()
        delegated = {"username": "operator", "password": "operator-pass"}
        client.post("/api/v1/users", headers=headers, json={**delegated, "role_ids": [role["id"]]}).raise_for_status()
        other = bearer(client.post("/api/v1/auth/login", json=delegated).raise_for_status().json())
        url = f"/api/v1/users/{admin['user']['id']}/reset-password"
        new = {"password": "changed-password"}
        assert client.post(url, json=new, headers=other).status_code == 403
        client.post(url, json=new, headers=headers).raise_for_status()
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
        assert client.get("/api/v1/auth/me", headers=other).status_code == 200
        assert client.post("/api/v1/auth/login", json={**original, **new}).raise_for_status().json()["user"] == admin["user"]


def test_admin_registration_requires_windows_admin_and_paired_desktop(tmp_path, monkeypatch):
    original = {"username": "original", "password": "initial-admin-pass"}
    changed = {"username": "replacement", "password": "replacement-pass"}
    url = "/api/v1/auth/reset-admin"
    monkeypatch.setattr("backend.api.auth.is_local_administrator", lambda: True)
    with desktop(tmp_path, "") as (client, _):
        client.post("/api/v1/auth/bootstrap", json=original).raise_for_status()
        assert client.post(url, json=changed).status_code == 403
    with desktop(tmp_path, "paired") as (client, _):
        assert client.post(url, json=changed, headers={"X-GeoSpectrum-Process-Key": "wrong"}).status_code == 403
        monkeypatch.setattr("backend.api.auth.is_local_administrator", lambda: False)
        assert client.post(url, json=changed).status_code == 403
        client.post("/api/v1/auth/login", json=original).raise_for_status()
        assert client.post("/api/v1/auth/login", json=changed).status_code == 401


def test_reset_replaces_only_admin_credentials_and_revokes_previous_logins(tmp_path, monkeypatch):
    original = {"username": "admin", "password": "original-pass"}
    new = {"username": "new-admin", "password": "replacement-pass"}
    url = "/api/v1/auth/reset-admin"
    monkeypatch.setattr("backend.api.auth.is_local_administrator", lambda: True)
    with desktop(tmp_path, "paired") as (client, runtime):
        assert client.post(url, json=new).status_code == 409
        client.post("/api/v1/auth/bootstrap", json=original).raise_for_status()
        session = client.post("/api/v1/auth/login", json={**original, "remember_desktop": True}).raise_for_status().json()
        admin_id = session["user"]["id"]
        with runtime.database.write() as db:
            method_id = db.execute("INSERT INTO methods(name,created_at,updated_at) VALUES ('T2','x','x')").lastrowid
            db.execute(
                "INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,"
                "created_at,created_by) VALUES (?,1,'draft','{}','[]','x',?)", (method_id, admin_id),
            )
        viewer = {"username": "reader", "password": "reader-pass"}
        roles = client.get("/api/v1/roles", headers=bearer(session)).raise_for_status().json()
        read_only = next(role["id"] for role in roles if role["name"] == "read_only_auditor")
        client.post("/api/v1/users", headers=bearer(session), json={**viewer, "role_ids": [read_only]}).raise_for_status()
        other = client.post("/api/v1/auth/login", json=viewer).raise_for_status().json()
        assert client.post(url, json={**new, "username": "reader"}).status_code == 409
        assert client.post(url, json={**new, "password": "short"}).status_code == 422
        client.get("/api/v1/auth/me", headers=bearer(session)).raise_for_status()
        assert client.post(url, json=new).raise_for_status().json() == {"id": admin_id, "updated": True}
        assert client.get("/api/v1/auth/me", headers=bearer(session)).status_code == 401
        assert client.get("/api/v1/auth/me", headers=bearer(other)).json()["id"] == other["user"]["id"]
        assert client.post("/api/v1/auth/login", json=original).status_code == 401
        assert client.post("/api/v1/auth/login", json={**original, "username": new["username"]}).status_code == 401
        assert client.post("/api/v1/auth/bootstrap", json=original).status_code == 409
        with runtime.database.read() as db:
            assert db.execute("SELECT created_by FROM method_versions WHERE method_id=?", (method_id,)).fetchone()[0] == admin_id
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.execute("SELECT count(*) FROM users").fetchone()[0] == 2
            assert db.execute("SELECT password_hash FROM users WHERE id=?", (admin_id,)).fetchone()[0].startswith("$argon2id$")
            event, = db.execute("SELECT * FROM audit_events WHERE action='user.admin.reset'").fetchall()
            assert event["target_id"] == admin_id and new["password"] not in event["details_json"]
    with desktop(tmp_path, "restart") as (client, _):
        assert client.post("/api/v1/auth/resume", json={"desktop_ticket": session["desktop_ticket"]}).status_code == 401
        signed_in = client.post("/api/v1/auth/login", json=new).raise_for_status().json()
        assert signed_in["user"] == {**session["user"], "username": new["username"]}


def test_multiple_admins_must_select_an_existing_enabled_administrator(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.api.auth.is_local_administrator", lambda: True)
    with desktop(tmp_path, "paired") as (client, _):
        original = {"username": "admin", "password": "original-pass"}
        client.post("/api/v1/auth/bootstrap", json=original).raise_for_status()
        first = client.post("/api/v1/auth/login", json=original).raise_for_status().json()
        headers = bearer(first)
        roles = client.get("/api/v1/roles", headers=headers).json()
        admin_role = next(role["id"] for role in roles if role["name"] == "system_administrator")
        second = client.post("/api/v1/users", headers=headers, json={
            **original, "username": "second", "role_ids": [admin_role],
        }).raise_for_status().json()
        url = "/api/v1/auth/reset-admin"
        new = {"username": "second", "password": "new-secret"}
        assert client.post(url, json={**new, "username": "unknown"}).status_code == 409
        assert client.post(url, json=new).raise_for_status().json()["id"] == second["id"]
        client.post("/api/v1/auth/login", json=new).raise_for_status()
        client.patch(f"/api/v1/users/{second['id']}", headers=headers, json={"enabled": False}).raise_for_status()
        assert client.post(url, json=new).status_code == 409
        assert client.post("/api/v1/auth/login", json=new).status_code == 401
        client.post("/api/v1/auth/login", json=original).raise_for_status()


def test_desktop_login_survives_restart_but_not_logout(tmp_path, monkeypatch):
    admin = {"username": "operator", "password": "test-local-operator"}
    with desktop(tmp_path, "first") as (client, runtime):
        client.post("/api/v1/auth/bootstrap", json=admin).raise_for_status()
        session = client.post("/api/v1/auth/login", json={**admin, "remember_desktop": True}).raise_for_status().json()
        assert session["expires_at"] is None
        saved = {"desktop_ticket": session["desktop_ticket"]}
        assert admin["password"] not in str(saved) and session["access_token"] not in str(saved)
        with runtime.database.read() as db:
            verifier = db.execute("SELECT value FROM app_metadata WHERE key LIKE 'auth.desktop_login.%'").fetchone()[0]
            assert len(verifier) == 64 and verifier not in saved.values()
            assert all(session["desktop_ticket"] not in row[0] for row in db.execute("SELECT details_json FROM audit_events"))

        class Future(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz or timezone.utc) + timedelta(days=3650)

        with monkeypatch.context() as patch:
            patch.setattr("backend.auth.datetime", Future)
            assert client.get("/api/v1/auth/me", headers=bearer(session)).status_code == 200

    with desktop(tmp_path, "second") as (client, _):
        assert client.get("/api/v1/auth/me", headers=bearer(session)).status_code == 401
        wrong_key = {"X-GeoSpectrum-Process-Key": "first"}
        assert client.post("/api/v1/auth/resume", json=saved, headers=wrong_key).status_code == 403
        blob = bytearray(base64.b64decode(saved["desktop_ticket"]))
        blob[-1] ^= 1
        for invalid in ["expired!", base64.b64encode(blob).decode()]:
            assert client.post("/api/v1/auth/resume", json={"desktop_ticket": invalid}).status_code == 401
        restored = client.post("/api/v1/auth/resume", json=saved).raise_for_status().json()
        assert restored["user"] == session["user"] and restored["access_token"] != session["access_token"]
        assert restored["expires_at"] is None
        assert client.post("/api/v1/auth/logout", headers=bearer(restored)).status_code == 204
        assert client.get("/api/v1/auth/me", headers=bearer(restored)).status_code == 401
    with desktop(tmp_path, "third") as (client, _):
        assert client.post("/api/v1/auth/resume", json=saved).status_code == 401


def test_desktop_rechecks_account_scope_and_revokes_changed_grants(tmp_path):
    data = tmp_path / "data"
    admin = {"username": "operator", "password": "test-local-admin"}
    credentials = {"username": "viewer", "password": "test-viewer-only"}
    with desktop(data, "first") as (client, _):
        client.post("/api/v1/auth/bootstrap", json=admin).raise_for_status()
        headers = bearer(client.post("/api/v1/auth/login", json=admin).raise_for_status().json())
        role = client.post("/api/v1/roles", headers=headers, json={
            "name": "prior", "permission_keys": ["help.read"],
        }).raise_for_status().json()
        user_id = client.post("/api/v1/users", headers=headers, json={
            **credentials, "role_ids": [role["id"]],
        }).raise_for_status().json()["id"]
        session = client.post("/api/v1/auth/login", json={**credentials, "remember_desktop": True}).raise_for_status().json()
        saved = {"desktop_ticket": session["desktop_ticket"]}
    other = tmp_path / "other-install"
    other.mkdir()
    (other / "data-location.json").write_text(json.dumps({"current": str(data.resolve())}), encoding="utf-8")
    with desktop(data, "other", other) as (client, _):
        assert client.post("/api/v1/auth/resume", json=saved).status_code == 401
    with desktop(data, "") as (client, _):
        assert client.post("/api/v1/auth/resume", json=saved).status_code == 401
        web = client.post("/api/v1/auth/login", json={**credentials, "remember_desktop": True}).raise_for_status().json()
        assert web["expires_at"] and "desktop_ticket" not in web
    with desktop(data, "second") as (client, _):
        headers = bearer(client.post("/api/v1/auth/login", json=admin).raise_for_status().json())
        session = client.post("/api/v1/auth/resume", json=saved).raise_for_status().json()
        assert session["user"]["permissions"] == ["help.read"]
        client.patch(f"/api/v1/roles/{role['id']}", headers=headers, json={"permission_keys": ["methods.read"]}).raise_for_status()
        assert client.get("/api/v1/auth/me", headers=bearer(session)).status_code == 401
        assert client.post("/api/v1/auth/resume", json=saved).status_code == 401
        new = client.post("/api/v1/auth/login", json={**credentials, "remember_desktop": True}).raise_for_status().json()
        for enabled in (False, True):
            client.patch(f"/api/v1/users/{user_id}", headers=headers, json={"enabled": enabled}).raise_for_status()
            assert client.post("/api/v1/auth/resume", json={"desktop_ticket": new["desktop_ticket"]}).status_code == 401
