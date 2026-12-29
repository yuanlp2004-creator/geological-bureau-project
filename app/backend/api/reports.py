"""Reports API boundary; business services retain their existing behavior."""

from __future__ import annotations
from typing import Any
from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from ..schemas.reports import (
    ReportCreate, ReportExport, ReportExportResponse, ReportResponse, ReportSourceResponse, ReportSummaryResponse,
)
from ..auth import Session
from ..modules.reports import ReportError
from ..runtime import Runtime
from .dependencies import get_runtime, require_permission
from .errors import translate_errors

router = APIRouter()


@router.get('/api/v1/reports/legacy-sources', tags=['reports'], response_model=list[ReportSourceResponse])
def legacy_report_sources(_: Session = Depends(require_permission('reports.read')), runtime: Runtime = Depends(get_runtime)) -> list[dict]:
    return runtime.reports_service().legacy_sources()


@router.get("/api/v1/reports/templates", tags=["reports"])
def list_report_templates(
    _: Session = Depends(require_permission("reports.read")), *, runtime: Runtime = Depends(get_runtime)
) -> list[dict[str, Any]]:
    return runtime.reports_service().templates()


@router.get("/api/v1/reports", tags=["reports"], response_model=list[ReportSummaryResponse], response_model_exclude_unset=True)
def list_reports(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None, ge=1),
    report_number: str | None = Query(default=None, max_length=100),
    single_run_id: int | None = Query(default=None, ge=1),
    _: Session = Depends(require_permission("reports.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict[str, Any]]:
    return runtime.reports_service().list(
        limit, before_id=before_id, report_number=report_number, single_run_id=single_run_id
    )


@router.get("/api/v1/reports/printers", tags=["reports"])
def list_report_printers(
    _: Session = Depends(require_permission("reports.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    return {"printers": runtime.reports_service().printers()}


@router.post("/api/v1/reports", status_code=201, tags=["reports"], response_model=ReportResponse, response_model_exclude_unset=True)
def create_report(
    payload: ReportCreate,
    session: Session = Depends(require_permission("reports.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(ReportError):
        return runtime.reports_service().create(payload.model_dump(mode="json"), session.user_id)


@router.get("/api/v1/reports/{report_id}", tags=["reports"], response_model=ReportResponse, response_model_exclude_unset=True)
def get_report(
    report_id: int, _: Session = Depends(require_permission("reports.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    with translate_errors(ReportError):
        return runtime.reports_service().get(report_id)


@router.get("/api/v1/reports/{report_id}/preview", response_class=HTMLResponse, tags=["reports"])
def preview_report(
    report_id: int,
    session: Session = Depends(require_permission("reports.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> HTMLResponse:
    with translate_errors(ReportError):
        return HTMLResponse(
            runtime.reports_service().preview(report_id, session.user_id), headers={"Cache-Control": "no-store"}
        )


@router.post("/api/v1/reports/{report_id}/confirm", tags=["reports"], response_model=ReportResponse, response_model_exclude_unset=True)
def confirm_report(
    report_id: int,
    session: Session = Depends(require_permission("reports.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(ReportError):
        return runtime.reports_service().confirm(report_id, session.user_id)


@router.post("/api/v1/reports/{report_id}/exports", tags=["reports"], response_model=ReportExportResponse, response_model_exclude_unset=True)
def export_report(
    report_id: int,
    payload: ReportExport,
    session: Session = Depends(require_permission("reports.export")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> Any:
    with translate_errors(ReportError):
        result = runtime.reports_service().export(report_id, payload.model_dump(mode="json"), session.user_id)
    return result


@router.get("/api/v1/reports/{report_id}/exports", tags=["reports"])
def list_report_exports(
    report_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    _: Session = Depends(require_permission("reports.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict[str, Any]]:
    return runtime.reports_service().exports(report_id, limit)
