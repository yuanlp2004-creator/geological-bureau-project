"""Legacy Migration API boundary; business services retain their existing behavior."""

from __future__ import annotations
import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from ..schemas.legacy_migration import (
    LegacyMigrationStageRequest,
    LegacyMigrationCommitRequest,
)
from ..auth import Session
from ..modules.legacy_migration import LegacyMigrationError, OPEN_RULES, open_legacy_file
from ..modules.legacy_sources import discover_sources
from ..runtime import Runtime
from ..work_files import OPEN_RULES as WORK_FILE_RULES
from .dependencies import get_runtime, require_permission, require_session
from .errors import http_error, translate_errors
from ..schemas.legacy_open import LegacyOpenRequest
from ..modules.result_migration import ResultMigrationError
from ..modules.dispersion import DispersionError

router = APIRouter()


@router.get('/api/v1/legacy-migration/open-options', tags=['legacy-migration'])
def workspace_open_options(session: Session = Depends(require_session)) -> dict:
    options = {purpose: {'extensions': sorted(ext[1:] for ext in rules[0])}
               for purpose, rules in OPEN_RULES.items() if set(rules[1:]).issubset(session.permissions)}
    for purpose in ('methods', 'dispersion', 'evaporation', 'edt-conversion'):
        _, required, extensions = WORK_FILE_RULES[purpose]
        if required.issubset(session.permissions):
            options.setdefault(purpose, {'extensions': sorted(ext[1:] for ext in extensions)})
    return options


@router.post('/api/v1/legacy-migration/open-file', tags=['legacy-migration'], response_model=dict)
def open_workspace_file(payload: LegacyOpenRequest, request: Request, session: Session = Depends(require_session),
                        runtime: Runtime = Depends(get_runtime)) -> dict | StreamingResponse:
    if not set(OPEN_RULES[payload.purpose][1:]).issubset(session.permissions):
        raise HTTPException(status_code=403, detail='permission denied')
    accept = request.headers.get('accept')
    stream = (payload.purpose == 'spectra' and accept == 'application/x-ndjson') or (
        payload.purpose in {'analysis', 'full-time'} and accept == 'application/x-ndjson; profile=header'
    )
    if stream and Path(payload.path.strip()).suffix.lower() == '.cmt':
        return StreamingResponse(
            _stream_cmt(payload, session, runtime), media_type='application/x-ndjson',
            headers={'Cache-Control': 'no-store'},
        )
    return _open(payload, session, runtime)


def _open(payload: LegacyOpenRequest, session: Session, runtime: Runtime, preview=None) -> dict:
    try:
        result = open_legacy_file(payload.path, payload.purpose, session.user_id,
                                methods=runtime.legacy_migration_service(), spectra=runtime.spectrum_migration_service(),
                                results=runtime.result_migration_service(), preview=preview)
        if payload.purpose == 'dispersion':
            result['task_ids'] = runtime.dispersion_service().open_legacy_records(result['record_ids'], session.user_id)
        return result
    except (LegacyMigrationError, ResultMigrationError, DispersionError) as exc:
        raise http_error(exc) from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail={'code': 'legacy_open_unreadable', 'message': '无法读取所选旧文件或同目录配置'}) from exc


async def _stream_cmt(payload: LegacyOpenRequest, session: Session, runtime: Runtime):
    """One authorized open. Only the final result can identify committed records."""
    loop = asyncio.get_running_loop()
    first = loop.create_future()

    def event(kind, value):
        return json.dumps({"type": kind, "data": value}, ensure_ascii=False, separators=(",", ":")) + "\n"

    def preview(item):
        if payload.purpose != 'spectra':
            # These permissions do not grant access to the viewer or measured points.
            header = {"sample_name": item["sample_name"] or "", "band_id": item["band_id"]}
            loop.call_soon_threadsafe(first.set_result, event("header", header))
            return
        data = runtime.spectrum_viewer_service().first_band_preview(item)
        if data is not None:
            loop.call_soon_threadsafe(first.set_result, event("preview", data))

    def save():
        # Streaming response headers release the HTTP middleware's request
        # slot. Keep the writer busy independently until commit or rollback,
        # including when the window disconnects after receiving the preview.
        recovery = runtime.sidecar_recovery
        if recovery is not None and not recovery.begin_request():
            return event("error", {"code": "update_in_progress", "message": "正在退出并安装更新"})
        try:
            result = _open(payload, session, runtime, preview)
            # Only selection fields are needed for analysis. The unprofiled
            # JSON response still includes complete layout and ignition JSON.
            records = result.pop("records", [])
            if payload.purpose == 'analysis':
                result["records"] = [{key: row[key] for key in ("id", "sample_name", "sample_no")} for row in records]
            return event("opened", result)
        except HTTPException as exc:
            return event("error", exc.detail)
        except Exception:
            logging.getLogger(__name__).exception("Opening CMT failed")
            return event("error", {"code": "legacy_open_failed", "message": "未能确认打开结果，请刷新核对"})
        finally:
            if recovery is not None:
                recovery.end_request()

    # Send progress over this request only. Do not broadcast measured data or
    # put it in a shared cache. Losing the UI must not retry a write.
    task = asyncio.create_task(run_in_threadpool(save))
    done, _ = await asyncio.wait((first, task), return_when=asyncio.FIRST_COMPLETED)
    if first in done:
        yield first.result()
    yield await asyncio.shield(task)


@router.get('/api/v1/legacy-migration/runs/{run_id}/preferences', tags=['legacy-migration'])
def preview_preferences(run_id: str, _: Session = Depends(require_permission('migration.read')), *, runtime: Runtime=Depends(get_runtime)) -> dict:
    with translate_errors(LegacyMigrationError):
        return runtime.legacy_migration_service().configuration_preferences(run_id)


@router.post('/api/v1/legacy-migration/runs/{run_id}/preferences', tags=['legacy-migration'])
def apply_preferences(run_id: str, session: Session = Depends(require_permission('migration.write')),
    _: Session = Depends(require_permission('settings.write')), *, runtime: Runtime=Depends(get_runtime)) -> dict:
    with translate_errors(LegacyMigrationError):
        return runtime.legacy_migration_service().configuration_preferences(run_id,session.user_id,apply=True)


@router.get("/api/v1/legacy-migration/sources", tags=["legacy-migration"])
def discover_method_sources(
    root: str | None = Query(default=None, max_length=2048),
    _: Session = Depends(require_permission("migration.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(LegacyMigrationError):
        return discover_sources("methods", root)


@router.get("/api/v1/legacy-migration/diagnostics", tags=["legacy-migration"])
def legacy_migration_diagnostics(
    _: Session = Depends(require_permission("migration.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict:
    return runtime.legacy_migration_service().diagnostics()


@router.post("/api/v1/legacy-migration/stage", tags=["legacy-migration"])
def stage_legacy_migration(
    payload: LegacyMigrationStageRequest,
    session: Session = Depends(require_permission("migration.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(LegacyMigrationError):
        return runtime.legacy_migration_service().stage(
            payload.mtd_path, payload.cfg_path, payload.opt_path, session.user_id
        )


@router.get("/api/v1/legacy-migration/runs", tags=["legacy-migration"])
def list_legacy_migration_runs(
    limit: int = Query(default=20, ge=1, le=100),
    _: Session = Depends(require_permission("migration.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    return {"runs": runtime.legacy_migration_service().list(limit)}


@router.get("/api/v1/legacy-migration/runs/{run_id}", tags=["legacy-migration"])
def get_legacy_migration_run(
    run_id: str, _: Session = Depends(require_permission("migration.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict:
    with translate_errors(LegacyMigrationError):
        return runtime.legacy_migration_service().get(run_id)


@router.post("/api/v1/legacy-migration/commit", tags=["legacy-migration"])
def commit_legacy_migration(
    payload: LegacyMigrationCommitRequest,
    session: Session = Depends(require_permission("migration.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(LegacyMigrationError):
        return runtime.legacy_migration_service().commit(payload.run_id, session.user_id)
