"""Identity HTTP boundary; account transactions belong to AuthService."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from ..auth import AuthError, Session
from ..desktop_login import is_local_administrator
from ..runtime import Runtime
from ..schemas.auth import (
    AccountUpdateResponse, AuthSessionResponse, AuthStatusResponse, BootstrapRequest, BootstrapResponse,
    CreatedRoleResponse, CreatedUserResponse, CurrentUserResponse, ListedRoleResponse, ListedUserResponse,
    LoginRequest, ResumeRequest, UserCreate, UserPasswordReset, UserUpdate, RoleCreate, RoleUpdate,
)
from .dependencies import get_runtime, require_permission, require_session

router = APIRouter()


@router.post("/api/v1/auth/bootstrap", status_code=201, tags=["auth"], response_model=BootstrapResponse)
def bootstrap(payload: BootstrapRequest, *, runtime: Runtime = Depends(get_runtime)) -> dict:
    try:
        return runtime.auth_service.bootstrap(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/v1/auth/reset-admin", tags=["auth"], response_model=AccountUpdateResponse)
def reset_admin(payload: BootstrapRequest, *, runtime: Runtime = Depends(get_runtime)) -> dict:
    # Middleware verifies the desktop process key. Standalone web access is never sufficient.
    if not runtime.process_key or not is_local_administrator():
        raise HTTPException(status_code=403, detail="仅本机 Windows 管理员可在桌面版重置密码。")
    try:
        result = runtime.auth_service.reset_admin(payload.username, payload.password)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    runtime.support_diagnostics.active_session()
    return result


@router.get("/api/v1/auth/status", tags=["auth"], response_model=AuthStatusResponse)
def auth_status(*, runtime: Runtime = Depends(get_runtime)) -> dict:
    """Public status used by the first-run UI; it never exposes account data."""
    return {"bootstrapped": runtime.auth_service.is_bootstrapped()}


@router.post("/api/v1/auth/login", tags=["auth"], response_model=AuthSessionResponse, response_model_exclude_unset=True)
def login(payload: LoginRequest, *, runtime: Runtime = Depends(get_runtime)) -> dict:
    desktop_dir = None
    if payload.remember_desktop and runtime.process_key:
        desktop_dir = runtime.config.startup_dir or runtime.config.data_dir
    result = runtime.auth_service.sign_in(payload.username, payload.password, desktop_dir)
    if not result:
        raise HTTPException(
            status_code=401,
            detail={"code": "auth_invalid_credentials", "message": "用户名或密码错误"},
        )
    token, session, ticket = result
    response = _session_response(token, session)
    if ticket:
        response["desktop_ticket"] = ticket
    return response


@router.post("/api/v1/auth/resume", tags=["auth"], response_model=AuthSessionResponse, response_model_exclude_unset=True)
def resume(payload: ResumeRequest, *, runtime: Runtime = Depends(get_runtime)) -> dict:
    # Only the desktop sidecar has a per-process key validated by the middleware.
    if runtime.process_key:
        result = runtime.auth_service.resume(payload.desktop_ticket, runtime.config.startup_dir or runtime.config.data_dir)
        if result:
            return _session_response(*result)
    raise HTTPException(status_code=401, detail="请重新登录")


def _session_response(token: str, session: Session) -> dict:
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": session.expires_at,
        "user": {
            "id": session.user_id,
            "username": session.username,
            "roles": session.roles,
            "permissions": sorted(session.permissions),
        },
    }


@router.get("/api/v1/auth/me", tags=["auth"], response_model=CurrentUserResponse)
def me(session: Session = Depends(require_session), *, runtime: Runtime = Depends(get_runtime)) -> dict:
    return {
        "id": session.user_id,
        "username": session.username,
        "roles": session.roles,
        "permissions": sorted(session.permissions),
        "expires_at": session.expires_at,
    }


@router.post("/api/v1/auth/logout", status_code=204, response_class=Response, tags=["auth"])
def logout(
    authorization: str | None = Header(default=None),
    session: Session = Depends(require_session),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    token = authorization.removeprefix("Bearer ").strip() if authorization else None
    if token:
        runtime.auth_service.logout(token)
        runtime.support_diagnostics.active_session()
    return Response(status_code=204)


@router.get("/api/v1/users", tags=["auth"], response_model=list[ListedUserResponse])
def users(
    _: Session = Depends(require_permission("users.read")), *, runtime: Runtime = Depends(get_runtime)
) -> list[dict]:
    try:
        return runtime.auth_service.list_users()
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/api/v1/users", status_code=201, tags=["auth"], response_model=CreatedUserResponse)
def create_user(
    payload: UserCreate,
    session: Session = Depends(require_permission("users.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    try:
        return runtime.auth_service.create_user(payload, session.user_id)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.patch("/api/v1/users/{user_id}", tags=["auth"], response_model=AccountUpdateResponse)
def update_user(
    user_id: int,
    payload: UserUpdate,
    session: Session = Depends(require_permission("users.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    try:
        user = runtime.auth_service.update_user(user_id, payload, session.user_id)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    runtime.support_diagnostics.active_session()
    return user


@router.post("/api/v1/users/{user_id}/reset-password", tags=["auth"], response_model=AccountUpdateResponse)
def reset_user_password(
    user_id: int,
    payload: UserPasswordReset,
    session: Session = Depends(require_permission("users.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    try:
        result = runtime.auth_service.reset_user_password(user_id, payload.password, session.user_id)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    runtime.support_diagnostics.active_session()
    return result


@router.get("/api/v1/roles", tags=["auth"], response_model=list[ListedRoleResponse])
def roles(
    _: Session = Depends(require_permission("users.read")), *, runtime: Runtime = Depends(get_runtime)
) -> list[dict]:
    try:
        return runtime.auth_service.list_roles()
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/api/v1/roles", status_code=201, tags=["auth"], response_model=CreatedRoleResponse)
def create_role(
    payload: RoleCreate,
    session: Session = Depends(require_permission("roles.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    try:
        return runtime.auth_service.create_role(payload, session.user_id)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.patch("/api/v1/roles/{role_id}", tags=["auth"], response_model=AccountUpdateResponse)
def update_role(
    role_id: int,
    payload: RoleUpdate,
    session: Session = Depends(require_permission("roles.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    try:
        role = runtime.auth_service.update_role(role_id, payload, session.user_id)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    runtime.support_diagnostics.active_session()
    return role


@router.get("/api/v1/audit", tags=["auth"])
def audit(
    _: Session = Depends(require_permission("audit.read")),
    limit: int = Query(default=100, ge=1, le=500),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict]:
    try:
        return runtime.auth_service.list_audit(limit)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
