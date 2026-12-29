from __future__ import annotations

import hashlib
import json
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .db import Database, utc_now
from .desktop_login import DesktopTicket
from .schemas.auth import UserCreate, UserUpdate, RoleCreate, RoleUpdate


PASSWORD_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

DESKTOP_ADMIN_NAME = "spectrum"
_PREVIOUS_ADMIN_NAME = "1"
_ADMIN_ID_KEY = "auth.builtin_administrator_id"

# These are system roles, not domain accounts.  Domain permissions can be added
# by later modules without changing the session or password model.
BUILTIN_ROLES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "system_administrator",
        "System administrator",
        (
            "users.read",
            "users.write",
            "roles.write",
            "audit.read",
            "settings.read",
            "settings.write",
            "runtime-events.read",
            "runtime-events.write",
            # The local administrator can bootstrap and maintain every
            # first-party module; narrower operators use domain roles.
            "methods.read",
            "methods.write",
            "migration.read",
            "migration.write",
            "spectrum-migration.read",
            "spectrum-migration.write",
            "result-migration.read",
            "result-migration.write",
            "spectra.read",
            "spectra.export",
            "samples.read",
            "samples.write",
            "devices.read",
            "devices.write",
            "devices.execute",
            "dispersion.read",
            "dispersion.write",
            "dispersion.execute",
            "acquisition.read",
            "acquisition.write",
            "acquisition.execute",
            "hardware-acquisition.read",
            "hardware-acquisition.execute",
            "mercury-calibration.read",
            "analysis.read",
            "analysis.execute",
            "analysis.intervene",
            "analysis.quality",
            "analysis.curve",
            "analysis.print",
            "postprocessing.read",
            "postprocessing.write",
            "postprocessing.execute",
            "postprocessing.export",
            "reports.read",
            "reports.write",
            "reports.export",
            "maintenance.read",
            "maintenance.write",
            "help.read",
            "about.read",
            "activation.manage",
            "support.manage",
        ),
    ),
    (
        "method_administrator",
        "Method administrator",
        (
            "settings.read",
            "runtime-events.read",
            "methods.read",
            "methods.write",
            "migration.read",
            "migration.write",
            "devices.read",
            "dispersion.read",
            "dispersion.write",
            "dispersion.execute",
            "reports.read",
            "help.read",
            "about.read",
        ),
    ),
    (
        "analyst",
        "Analyst",
        (
            "settings.read",
            "runtime-events.read",
            "methods.read",
            "samples.read",
            "samples.write",
            "spectra.read",
            "spectra.export",
            "devices.read",
            "dispersion.read",
            "acquisition.read",
            "acquisition.write",
            "acquisition.execute",
            "hardware-acquisition.read",
            "hardware-acquisition.execute",
            "mercury-calibration.read",
            "analysis.read",
            "analysis.execute",
            "analysis.intervene",
            "analysis.quality",
            "analysis.curve",
            "analysis.print",
            "postprocessing.read",
            "postprocessing.write",
            "postprocessing.execute",
            "postprocessing.export",
            "reports.read",
            "reports.write",
            "reports.export",
            "help.read",
            "about.read",
        ),
    ),
    (
        "read_only_auditor",
        "Read-only auditor",
        (
            "settings.read",
            "runtime-events.read",
            "audit.read",
            "spectra.read",
            "spectra.export",
            "devices.read",
            "dispersion.read",
            "acquisition.read",
            "hardware-acquisition.read",
            "mercury-calibration.read",
            "analysis.read",
            "postprocessing.read",
            "postprocessing.export",
            "reports.read",
            "reports.export",
            "maintenance.read",
            "help.read",
            "about.read",
        ),
    ),
)


def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    return PASSWORD_HASHER.hash(password)


def verify_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str) or not isinstance(encoded, str):
        return False
    try:
        return PASSWORD_HASHER.verify(encoded, password)
    except (InvalidHashError, VerificationError, VerifyMismatchError, ValueError, TypeError):
        return False


@dataclass(frozen=True)
class Session:
    user_id: int
    username: str
    roles: tuple[str, ...]
    permissions: frozenset[str]
    expires_at: datetime | None
    desktop_verifier: str | None = field(default=None, repr=False)


class AuthError(Exception):
    """Application error translated to HTTP only at the API boundary."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class AuthService:
    builtin_roles = BUILTIN_ROLES

    def __init__(self, database: Database, *, desktop_admin: bool = False):
        self.database = database
        self._desktop_admin = desktop_admin
        # Browser tokens and the desktop access token are process-local.
        self._session_lock = threading.RLock()
        self.sessions: dict[str, Session] = {}

    def is_bootstrapped(self) -> bool:
        with self.database.read() as db:
            return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None

    def _builtin_roles_fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.builtin_roles, ensure_ascii=False).encode("utf-8")).hexdigest()

    @staticmethod
    def _store_builtin_roles_fingerprint(db, fingerprint: str, now: str) -> None:
        db.execute(
            "INSERT INTO app_metadata(key, value, updated_at) VALUES ('builtin_roles_sha256', ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at "
            "WHERE app_metadata.value IS NOT excluded.value",
            (fingerprint, now),
        )

    @staticmethod
    def _builtin_admin_id(db) -> int | None:
        # A name alone never identifies the built-in account.
        row = db.execute(
            "SELECT u.id FROM users u JOIN app_metadata m ON m.value=CAST(u.id AS TEXT) "
            "WHERE m.key=? AND u.username IN (?,?)", (_ADMIN_ID_KEY, DESKTOP_ADMIN_NAME, _PREVIOUS_ADMIN_NAME),
        ).fetchone()
        return row[0] if row else None

    @staticmethod
    def _needs_desktop_admin(db) -> bool:
        if db.execute("SELECT 1 FROM users WHERE username=?", (DESKTOP_ADMIN_NAME,)).fetchone():
            return False
        marked = db.execute(
            "SELECT u.username FROM app_metadata m LEFT JOIN users u ON m.value=CAST(u.id AS TEXT) WHERE m.key=?",
            (_ADMIN_ID_KEY,),
        ).fetchone()
        return marked is None or marked[0] == _PREVIOUS_ADMIN_NAME

    def _provision_desktop_admin(self, db, now: str) -> None:
        # Recheck under BEGIN IMMEDIATE. Preserve the old account ID and its history.
        if not self._needs_desktop_admin(db):
            return
        user_id = self._builtin_admin_id(db)
        password_hash = hash_password("spectrum")
        if user_id is not None:
            db.execute("UPDATE users SET username=?,password_hash=?,updated_at=? WHERE id=?",
                       (DESKTOP_ADMIN_NAME, password_hash, now, user_id))
            db.execute("DELETE FROM app_metadata WHERE key=?", (self._grant_key(user_id),))
            db.execute(
                "INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json,created_at) "
                "VALUES (NULL,'user.update','user',?,?,?)",
                (user_id, json.dumps({"built_in": True, "credentials_rotated": True}), now),
            )
            return
        user_id = db.execute(
            "INSERT INTO users(username,password_hash,enabled,created_at,updated_at) VALUES (?,?,1,?,?)",
            (DESKTOP_ADMIN_NAME, password_hash, now, now),
        ).lastrowid
        db.execute(
            "INSERT INTO user_roles(user_id,role_id) VALUES (?,(SELECT id FROM roles WHERE name='system_administrator'))",
            (user_id,),
        )
        db.execute("INSERT INTO app_metadata(key,value,updated_at) VALUES (?,?,?)", (_ADMIN_ID_KEY, str(user_id), now))
        db.execute(
            "INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json,created_at) "
            "VALUES (NULL,'user.create','user',?,?,?)",
            (user_id, json.dumps({"username": DESKTOP_ADMIN_NAME, "built_in": True, "role": "system_administrator"}), now),
        )

    def synchronize_builtin_permissions(self) -> int:
        """Sync built-in grants while preserving permission keys and custom grants."""

        fingerprint = self._builtin_roles_fingerprint()
        with self.database.write() as db:
            provision = self._desktop_admin and self._needs_desktop_admin(db)
            if not provision and db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None:
                return 0
            stored = db.execute("SELECT value FROM app_metadata WHERE key='builtin_roles_sha256'").fetchone()
            if not provision and stored is not None and stored[0] == fingerprint:
                names = tuple(name for name, _, _ in self.builtin_roles)
                placeholders = ",".join("?" for _ in names)
                actual = {
                    tuple(row)
                    for row in db.execute(
                        "SELECT r.name, p.key FROM roles r LEFT JOIN role_permissions rp ON rp.role_id=r.id "
                        f"LEFT JOIN permissions p ON p.id=rp.permission_id WHERE r.name IN ({placeholders})",
                        names,
                    )
                }
                expected = {(name, key) for name, _, keys in self.builtin_roles for key in keys or (None,)}
                if actual == expected:
                    return 0

            db.execute("BEGIN IMMEDIATE")
            changes: list[dict[str, str]] = []
            for role_name, description, permission_keys in self.builtin_roles:
                db.execute(
                    "INSERT OR IGNORE INTO roles(name, description) VALUES (?, ?)",
                    (role_name, description),
                )
                role_id = int(db.execute("SELECT id FROM roles WHERE name=?", (role_name,)).fetchone()[0])
                expected = set(permission_keys)
                current = {
                    str(row[0])
                    for row in db.execute(
                        "SELECT p.key FROM permissions p JOIN role_permissions rp ON rp.permission_id=p.id WHERE rp.role_id=?",
                        (role_id,),
                    ).fetchall()
                }
                for permission_key in sorted(current - expected):
                    db.execute(
                        "DELETE FROM role_permissions WHERE role_id=? AND permission_id=(SELECT id FROM permissions WHERE key=?)",
                        (role_id, permission_key),
                    )
                    changes.append({"operation": "revoke", "role": role_name, "permission": permission_key})
                for permission_key in (key for key in permission_keys if key not in current):
                    db.execute(
                        "INSERT OR IGNORE INTO permissions(key, description) VALUES (?, ?)",
                        (permission_key, permission_key),
                    )
                    permission_id = int(
                        db.execute("SELECT id FROM permissions WHERE key=?", (permission_key,)).fetchone()[0]
                    )
                    cursor = db.execute(
                        "INSERT OR IGNORE INTO role_permissions(role_id, permission_id) VALUES (?, ?)",
                        (role_id, permission_id),
                    )
                    if cursor.rowcount:
                        changes.append({"operation": "grant", "role": role_name, "permission": permission_key})
            if changes:
                db.execute(
                    "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
                    "VALUES (NULL, 'role.permission.migrate', 'role', NULL, ?, ?)",
                    (json.dumps({"changes": changes}, ensure_ascii=False), utc_now()),
                )
            if provision:
                self._provision_desktop_admin(db, utc_now())
            self._store_builtin_roles_fingerprint(db, fingerprint, utc_now())
            return len(changes)

    def bootstrap(self, username: str, password: str) -> dict:
        username = username.strip()
        if not username:
            raise ValueError("username is required")
        password_hash = hash_password(password)
        with self.database.write() as db:
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise ValueError("bootstrap is already completed")

            now = utc_now()
            cur = db.execute(
                "INSERT INTO users(username, password_hash, enabled, created_at, updated_at) VALUES (?, ?, 1, ?, ?)",
                (username, password_hash, now, now),
            )
            user_id = cur.lastrowid
            role_ids: dict[str, int] = {}
            for role_name, description, permission_keys in self.builtin_roles:
                role_cursor = db.execute(
                    "INSERT INTO roles(name, description) VALUES (?, ?)",
                    (role_name, description),
                )
                role_id = int(role_cursor.lastrowid)
                role_ids[role_name] = role_id
                for permission_key in permission_keys:
                    db.execute(
                        "INSERT OR IGNORE INTO permissions(key, description) VALUES (?, ?)",
                        (permission_key, permission_key),
                    )
                    db.execute(
                        "INSERT INTO role_permissions(role_id, permission_id) "
                        "SELECT ?, id FROM permissions WHERE key = ?",
                        (role_id, permission_key),
                    )

            db.execute(
                "INSERT INTO user_roles(user_id, role_id) VALUES (?, ?)",
                (user_id, role_ids["system_administrator"]),
            )
            db.execute(
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
                "VALUES (?, 'bootstrap', 'user', ?, ?, ?)",
                (
                    user_id,
                    user_id,
                    json.dumps(
                        {
                            "roles": [
                                {"name": name, "permission_keys": list(permission_keys)}
                                for name, _, permission_keys in self.builtin_roles
                            ],
                            "password_scheme": "argon2id",
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
            self._store_builtin_roles_fingerprint(db, self._builtin_roles_fingerprint(), now)
        return {"username": username, "created": True}

    def reset_admin(self, username: str, password: str) -> dict:
        """Replace credentials in place after Windows authorization. Never reopen bootstrap."""
        username = username.strip()
        if not username:
            raise AuthError(422, "username is required")
        password_hash = hash_password(password)
        with self._session_lock:
            with self.database.write() as db:
                db.execute("BEGIN IMMEDIATE")
                admins = db.execute(
                    "SELECT u.id, u.username FROM users u JOIN user_roles ur ON ur.user_id=u.id "
                    "JOIN roles r ON r.id=ur.role_id WHERE u.enabled=1 AND r.name='system_administrator' AND u.id IS NOT ?",
                    (self._builtin_admin_id(db),),
                ).fetchall()
                if not admins:
                    raise AuthError(409, "没有可重置的个人管理员。内置管理员的密码固定。")
                # A new name is unambiguous only when there is one active administrator.
                target = admins[0] if len(admins) == 1 else next(
                    (row for row in admins if row["username"] == username), None
                )
                if target is None:
                    raise AuthError(409, "本机有多个系统管理员，请填写要重置的管理员原用户名。")
                user_id = target["id"]
                if db.execute("SELECT 1 FROM users WHERE username=? AND id<>?", (username, user_id)).fetchone():
                    raise AuthError(409, "username already exists")
                now = utc_now()
                db.execute(
                    "UPDATE users SET username=?, password_hash=?, updated_at=? WHERE id=?",
                    (username, password_hash, now, user_id),
                )
                db.execute("DELETE FROM app_metadata WHERE key=?", (self._grant_key(user_id),))
                db.execute(
                    "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
                    "VALUES (NULL, 'user.admin.reset', 'user', ?, ?, ?)",
                    (user_id, json.dumps({"previous_username": target["username"], "username": username,
                                          "authorized_by": "windows_administrator"}, ensure_ascii=False), now),
                )
            self._revoke_users({user_id})
        return {"id": user_id, "updated": True}

    def login(self, username: str, password: str) -> tuple[str, Session] | None:
        result = self.sign_in(username, password)
        return (result[0], result[1]) if result else None

    def sign_in(
        self, username: str, password: str, desktop_dir: Path | None = None
    ) -> tuple[str, Session, str | None] | None:
        # Password verification must not hold the database writer during acquisition.
        with self.database.read() as db:
            row = db.execute(
                "SELECT id, password_hash, enabled FROM users WHERE username = ?", (username.strip(),)
            ).fetchone()
        if not row or not row["enabled"] or not verify_password(password, row["password_hash"]):
            return None
        ticket, encoded = DesktopTicket.issue(row["id"], desktop_dir) if desktop_dir else (None, None)
        result = self._start_session(row["id"], ticket, password_hash=row["password_hash"])
        return (*result, encoded) if result else None

    def resume(self, encoded: str, desktop_dir: Path) -> tuple[str, Session] | None:
        ticket = DesktopTicket.open(encoded, desktop_dir)
        return self._start_session(ticket.user_id, ticket) if ticket else None

    @staticmethod
    def _grant_key(user_id: int) -> str:
        return f"auth.desktop_login.{user_id}"

    def _start_session(
        self, user_id: int, ticket: DesktopTicket | None, *, password_hash: str | None = None,
    ) -> tuple[str, Session] | None:
        # Read current grants on every restart. Never persist a bearer or a permission snapshot.
        with self._session_lock:
            with self.database.write() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT id, username, password_hash, enabled, updated_at FROM users WHERE id=?", (user_id,)
                ).fetchone()
                if not row or not row["enabled"]:
                    return None
                # A name conflict must not leave the previous built-in login or ticket usable.
                if user_id == self._builtin_admin_id(db) and (
                    not self._desktop_admin or row["username"] != DESKTOP_ADMIN_NAME
                ):
                    return None
                if password_hash is not None and row["password_hash"] != password_hash:
                    return None
                roles = tuple(r[0] for r in db.execute(
                    "SELECT r.name FROM roles r JOIN user_roles ur ON ur.role_id=r.id WHERE ur.user_id=? ORDER BY r.name",
                    (user_id,),
                ))
                permissions = frozenset(r[0] for r in db.execute(
                    "SELECT p.key FROM permissions p JOIN role_permissions rp ON rp.permission_id=p.id "
                    "JOIN user_roles ur ON ur.role_id=rp.role_id WHERE ur.user_id=?", (user_id,),
                ))
                verifier = ticket.verifier(row, roles, permissions) if ticket else None
                if password_hash is None:
                    stored = db.execute("SELECT value FROM app_metadata WHERE key=?", (self._grant_key(user_id),)).fetchone()
                    if not verifier or not stored or not secrets.compare_digest(stored[0], verifier):
                        return None
                elif verifier:
                    db.execute(
                        "INSERT INTO app_metadata(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) "
                        "DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                        (self._grant_key(user_id), verifier, utc_now()),
                    )
                db.execute(
                    "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
                    "VALUES (?, 'login', 'session', NULL, '{}', ?)", (user_id, utc_now()),
                )
            if verifier:
                self._drop_desktop_sessions(user_id)
            session = Session(user_id, row["username"], roles, permissions,
                              None if verifier else datetime.now(timezone.utc) + timedelta(hours=8), verifier)
            token = secrets.token_urlsafe(32)
            self.sessions[token] = session
            return token, session

    def get_session(self, token: str | None) -> Session | None:
        with self._session_lock:
            session = self.sessions.get(token or "")
            if session and (session.expires_at is None or session.expires_at > datetime.now(timezone.utc)):
                return session
            if token:
                self.sessions.pop(token, None)
            return None

    def list_users(self) -> list[dict]:
        with self.database.read() as db:
            builtin_id = self._builtin_admin_id(db)
            rows = db.execute(
                "SELECT id, username, enabled, created_at, updated_at FROM users ORDER BY username"
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["built_in"] = row["id"] == builtin_id
                role_rows = db.execute(
                    "SELECT r.id, r.name FROM roles r JOIN user_roles ur ON ur.role_id = r.id WHERE ur.user_id = ? ORDER BY r.name",
                    (row["id"],),
                ).fetchall()
                item["role_ids"] = [role["id"] for role in role_rows]
                item["roles"] = [role["name"] for role in role_rows]
                result.append(item)
            return result

    def list_roles(self) -> list[dict]:
        with self.database.read() as db:
            rows = db.execute("SELECT id, name, description FROM roles ORDER BY name").fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["permission_keys"] = [
                    permission[0]
                    for permission in db.execute(
                        "SELECT p.key FROM permissions p JOIN role_permissions rp ON rp.permission_id=p.id WHERE rp.role_id=? ORDER BY p.key",
                        (row["id"],),
                    ).fetchall()
                ]
                item["built_in"] = row["name"] in {role[0] for role in self.builtin_roles}
                result.append(item)
            return result

    def list_audit(self, limit: int = 100) -> list[dict]:
        with self.database.read() as db:
            return [
                dict(row)
                for row in db.execute(
                    (
                        "SELECT id, actor_user_id, action, target_type, target_id, details_json, "
                        "created_at FROM audit_events ORDER BY id DESC LIMIT ?"
                    ),
                    (limit,),
                ).fetchall()
            ]

    def create_user(self, payload: UserCreate, actor_user_id: int) -> dict:
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        username = payload.username.strip()
        if not username:
            raise AuthError(status_code=422, detail="username is required")
        try:
            with self.database.write() as db:
                if len(payload.role_ids) != len(set(payload.role_ids)):
                    raise AuthError(status_code=422, detail="duplicate role")
                if payload.role_ids:
                    placeholders = ",".join("?" for _ in payload.role_ids)
                    role_count = db.execute(
                        f"SELECT COUNT(*) FROM roles WHERE id IN ({placeholders})", payload.role_ids
                    ).fetchone()[0]
                    if role_count != len(set(payload.role_ids)):
                        raise AuthError(status_code=422, detail="unknown role")
                cur = db.execute(
                    "INSERT INTO users(username, password_hash, enabled, created_at, updated_at) VALUES (?, ?, 1, ?, ?)",
                    (username, hash_password(payload.password), now, now),
                )
                user_id = cur.lastrowid
                for role_id in payload.role_ids:
                    db.execute("INSERT INTO user_roles(user_id, role_id) VALUES (?, ?)", (user_id, role_id))
                db.execute(
                    (
                        "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                        "details_json, created_at) VALUES (?, 'user.create', 'user', ?, ?, ?)"
                    ),
                    (
                        actor_user_id,
                        user_id,
                        json.dumps({"username": username, "role_ids": payload.role_ids}, ensure_ascii=False),
                        now,
                    ),
                )
        except ValueError as exc:
            raise AuthError(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise AuthError(status_code=409, detail="username already exists") from exc
            raise
        return {"id": user_id, "username": username, "enabled": True, "role_ids": payload.role_ids}

    @staticmethod
    def _require_manager(db) -> None:
        manager = db.execute(
            (
                "SELECT u.id FROM users u JOIN user_roles ur ON ur.user_id=u.id JOIN "
                "role_permissions rp ON rp.role_id=ur.role_id JOIN permissions p ON "
                "p.id=rp.permission_id WHERE u.enabled=1 AND p.key IN "
                "('users.write','roles.write') GROUP BY u.id HAVING COUNT(DISTINCT p.key)=2 "
                "LIMIT 1"
            )
        ).fetchone()
        if manager is None:
            raise AuthError(status_code=409, detail="至少保留一个启用且具有用户授权和角色维护权限的账户")

    def _drop_desktop_sessions(self, user_id: int) -> None:
        for token, session in list(self.sessions.items()):
            if session.user_id == user_id and session.desktop_verifier:
                self.sessions.pop(token, None)

    def _revoke_users(self, user_ids) -> None:
        with self._session_lock:
            for token, session in list(self.sessions.items()):
                if session.user_id in user_ids:
                    self.sessions.pop(token, None)

    def reset_user_password(self, user_id: int, password: str, actor_user_id: int) -> dict:
        # Do the expensive hash outside the writer, then recheck authority under the lock.
        password_hash = hash_password(password)
        with self._session_lock:
            with self.database.write() as db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute(
                    "SELECT 1 FROM users u JOIN user_roles ur ON ur.user_id=u.id "
                    "JOIN roles r ON r.id=ur.role_id WHERE u.id=? AND u.enabled=1 AND r.name='system_administrator'",
                    (actor_user_id,),
                ).fetchone():
                    raise AuthError(403, "仅系统管理员可重置个人账户密码。")
                if user_id == self._builtin_admin_id(db):
                    raise AuthError(409, "内置管理员的密码固定，不能重置。")
                now = utc_now()
                changed = db.execute(
                    "UPDATE users SET password_hash=?, updated_at=? WHERE id=?", (password_hash, now, user_id)
                )
                if changed.rowcount != 1:
                    raise AuthError(404, "该账户不存在，请刷新账户列表。")
                db.execute("DELETE FROM app_metadata WHERE key=?", (self._grant_key(user_id),))
                db.execute(
                    "INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json,created_at) "
                    "VALUES (?, 'user.password.reset', 'user', ?, '{}', ?)",
                    (actor_user_id, user_id, now),
                )
            self._revoke_users({user_id})
        return {"id": user_id, "updated": True}

    def update_user(self, user_id: int, payload: UserUpdate, actor_user_id: int) -> dict:
        with self.database.write() as db:
            if user_id == self._builtin_admin_id(db):
                raise AuthError(409, "不能停用内置管理员或更改其角色。")
            if not db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
                raise AuthError(status_code=404, detail="user not found")
            if payload.enabled is False and user_id == actor_user_id:
                raise AuthError(status_code=422, detail="cannot disable the current user")
            if payload.role_ids is not None and payload.role_ids:
                if len(payload.role_ids) != len(set(payload.role_ids)):
                    raise AuthError(status_code=422, detail="duplicate role")
                placeholders = ",".join("?" for _ in payload.role_ids)
                role_count = db.execute(
                    f"SELECT COUNT(*) FROM roles WHERE id IN ({placeholders})", payload.role_ids
                ).fetchone()[0]
                if role_count != len(set(payload.role_ids)):
                    raise AuthError(status_code=422, detail="unknown role")
            now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            if payload.enabled is not None:
                db.execute("UPDATE users SET enabled=?, updated_at=? WHERE id=?", (int(payload.enabled), now, user_id))
            if payload.role_ids is not None:
                db.execute("DELETE FROM user_roles WHERE user_id=?", (user_id,))
                for role_id in payload.role_ids:
                    db.execute("INSERT INTO user_roles(user_id, role_id) VALUES (?, ?)", (user_id, role_id))
            self._require_manager(db)
            db.execute("DELETE FROM app_metadata WHERE key=?", (self._grant_key(user_id),))
            db.execute(
                (
                    "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                    "details_json, created_at) VALUES (?, 'user.permission.change', 'user', ?, ?, ?)"
                ),
                (actor_user_id, user_id, json.dumps(payload.model_dump(exclude_none=True), ensure_ascii=False), now),
            )
        self._revoke_users({user_id})
        return {"id": user_id, "updated": True}

    def create_role(self, payload: RoleCreate, actor_user_id: int) -> dict:
        name = payload.name.strip()
        if not name:
            raise AuthError(status_code=422, detail="role name is required")
        try:
            with self.database.write() as db:
                cur = db.execute(
                    "INSERT INTO roles(name, description) VALUES (?, ?)", (name, payload.description.strip())
                )
                role_id = cur.lastrowid
                for key in sorted(set(payload.permission_keys)):
                    db.execute("INSERT OR IGNORE INTO permissions(key, description) VALUES (?, ?)", (key, key))
                    db.execute(
                        "INSERT INTO role_permissions(role_id, permission_id) SELECT ?, id FROM permissions WHERE key=?",
                        (role_id, key),
                    )
                db.execute(
                    (
                        "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                        "details_json, created_at) VALUES (?, 'role.permission.change', 'role', ?, ?, ?)"
                    ),
                    (
                        actor_user_id,
                        role_id,
                        json.dumps({"permission_keys": sorted(set(payload.permission_keys))}, ensure_ascii=False),
                        utc_now(),
                    ),
                )
        except Exception as exc:
            if "UNIQUE" in str(exc):
                raise AuthError(status_code=409, detail="role already exists") from exc
            raise
        return {"id": role_id, "name": name, "permission_keys": sorted(set(payload.permission_keys))}

    def update_role(self, role_id: int, payload: RoleUpdate, actor_user_id: int) -> dict:
        with self.database.write() as db:
            row = db.execute("SELECT name FROM roles WHERE id=?", (role_id,)).fetchone()
            if not row:
                raise AuthError(status_code=404, detail="role not found")
            if row["name"] in {"system_administrator", "method_administrator", "analyst", "read_only_auditor"}:
                raise AuthError(status_code=422, detail="built-in role cannot be changed")
            if payload.description is not None:
                db.execute("UPDATE roles SET description=? WHERE id=?", (payload.description.strip(), role_id))
            if payload.permission_keys is not None:
                db.execute("DELETE FROM role_permissions WHERE role_id=?", (role_id,))
                for key in sorted(set(payload.permission_keys)):
                    db.execute("INSERT OR IGNORE INTO permissions(key, description) VALUES (?, ?)", (key, key))
                    db.execute(
                        "INSERT INTO role_permissions(role_id, permission_id) SELECT ?, id FROM permissions WHERE key=?",
                        (role_id, key),
                    )
            self._require_manager(db)
            affected = {row[0] for row in db.execute("SELECT user_id FROM user_roles WHERE role_id=?", (role_id,))}
            db.executemany("DELETE FROM app_metadata WHERE key=?", [(self._grant_key(uid),) for uid in affected])
            db.execute(
                (
                    "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                    "details_json, created_at) VALUES (?, 'role.permission.change', 'role', ?, ?, ?)"
                ),
                (
                    actor_user_id,
                    role_id,
                    json.dumps(payload.model_dump(exclude_none=True), ensure_ascii=False),
                    utc_now(),
                ),
            )
        self._revoke_users(affected)
        return {"id": role_id, "updated": True}

    def logout(self, token: str) -> None:
        with self._session_lock:
            session = self.sessions.pop(token, None)
            if session and session.desktop_verifier:
                with self.database.write() as db:
                    db.execute("DELETE FROM app_metadata WHERE key=? AND value=?",
                               (self._grant_key(session.user_id), session.desktop_verifier))
