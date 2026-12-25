"""Postprocessing API boundary; business services retain their existing behavior."""

from __future__ import annotations
import json
from typing import Any
from typing import Literal
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from ..db import utc_now
from ..schemas.postprocessing import (
    FullTimeExportRequest,
    PostProcessingConversionRequest,
    PostProcessingRecalculateRequest,
    PostProcessingExportRequest,
    PreparedImportRequest,
    PreparedDispersionRequest,
    RecalculationCurveDraft,
)
from ..schemas.postprocessing_responses import (
    PostProcessingConversion,
    PostProcessingConversions,
    PostProcessingExport,
    PostProcessingExports,
    PostProcessingInterval,
    PostProcessingRecalculation,
    PostProcessingRecalculationOptions,
    PostProcessingRecalculations,
    PostProcessingRecords,
    RecalculationCurveDetail,
)
from ..auth import Session
from ..modules.postprocessing import OutputSources, PostProcessingError
from ..runtime import Runtime
from .dependencies import get_runtime, require_permission, require_session
from .errors import http_error, translate_errors

router = APIRouter()


class LegacyIntensityOutputRequest(BaseModel):
    record_ids: list[int] = Field(min_length=1, max_length=200)
    format: Literal['excel', 'pdf', 'print'] | None = None
    printer_name: str | None = Field(default=None, max_length=255)


@router.post('/api/v1/postprocessing/legacy-intensity-output', tags=['postprocessing'])
def legacy_intensity_output(payload: LegacyIntensityOutputRequest,
                            session: Session = Depends(require_permission('postprocessing.export')),
                            runtime: Runtime = Depends(get_runtime)) -> dict:
    if len(set(payload.record_ids)) != len(payload.record_ids):
        raise HTTPException(422, detail={'code': 'intensity_sources_invalid', 'message': '请选择不重复的 PDT 来源'})
    try:
        return runtime.postprocessing_service().legacy_intensity_output(
            payload.record_ids, payload.format, payload.printer_name, session.user_id)
    except PostProcessingError as exc:
        raise http_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={'code': 'intensity_output_invalid', 'message': str(exc)}) from exc


@router.post('/api/v1/postprocessing/intensity-table',tags=['postprocessing'])
def export_intensity_table(record_ids: list[int],format: str=Query(default='txt',pattern='^(txt|csv|excel|pdf|print)$'),
    session:Session=Depends(require_permission('postprocessing.export')),*,runtime:Runtime=Depends(get_runtime)):
    from fastapi.responses import Response
    if not record_ids or len(record_ids)>200 or len(record_ids)!=len(set(record_ids)):
        raise HTTPException(422,detail={'code':'intensity_sources_invalid','message':'请选择不重复的 PDT 来源'})
    try:content,media=runtime.postprocessing_service().intensity_table(record_ids,format,session.user_id)
    except PostProcessingError as exc:raise http_error(exc) from exc
    except ValueError as exc:raise HTTPException(422,detail=str(exc)) from exc
    return Response(content,media_type=media,headers={'Content-Disposition':'attachment; filename=pdt-intensity.'+('pdf' if format in {'pdf','print'} else 'xls' if format=='excel' else format)})


OutputTab = Literal['reports', 'intensity', 'full-time']


class SourceSelection(BaseModel):
    source_id: str = Field(min_length=1, max_length=128)


def _output_sources(runtime: Runtime, session: Session, tab: OutputTab, selection: SourceSelection | None = None):
    permission = {'reports': 'reports.read', 'intensity': 'analysis.read', 'full-time': 'postprocessing.read'}[tab]
    if permission not in session.permissions:
        raise HTTPException(403, detail='permission denied')
    catalog = OutputSources(runtime.database, runtime.analysis_service(), runtime.postprocessing_service().full_time)
    access = dict(include_analysis='analysis.read' in session.permissions,
                  include_pdt='postprocessing.export' in session.permissions)
    if selection:
        with translate_errors(PostProcessingError):
            return catalog.select(tab, selection.source_id, session.user_id, **access)
    return catalog.options(tab, **access)


@router.get('/api/v1/postprocessing/output-sources/{tab}', tags=['postprocessing'])
def output_sources(tab: Literal['reports', 'intensity'], session: Session = Depends(require_session),
                   runtime: Runtime = Depends(get_runtime)) -> dict:
    return _output_sources(runtime, session, tab)


@router.post('/api/v1/postprocessing/output-sources/{tab}/select', tags=['postprocessing'])
def select_output_source(tab: OutputTab, payload: SourceSelection, session: Session = Depends(require_session),
                         runtime: Runtime = Depends(get_runtime)) -> dict:
    return _output_sources(runtime, session, tab, payload)


@router.get('/api/v1/postprocessing/full-time', tags=['postprocessing'])
def full_time_options(session: Session = Depends(require_permission('postprocessing.read')),
                      *, runtime: Runtime = Depends(get_runtime)) -> dict:
    return _output_sources(runtime, session, 'full-time')


@router.post('/api/v1/postprocessing/full-time/export', tags=['postprocessing'])
def export_full_time(payload: FullTimeExportRequest, session: Session = Depends(require_permission('postprocessing.export')),
                     *, runtime: Runtime = Depends(get_runtime)) -> Response:
    with translate_errors(PostProcessingError):
        content = runtime.postprocessing_service().full_time.export(payload.model_dump(), session.user_id)
    return Response(content, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': 'attachment; filename="full-time.xlsx"'})


@router.get('/api/v1/postprocessing/prepared-import', tags=['postprocessing'])
def prepared_import_options(source_sha256: str | None = Query(default=None, max_length=128),
                            source_task_id: int | None = Query(default=None, ge=1, le=2**63-1),
                            _: Session = Depends(require_permission('postprocessing.read')),
                            runtime: Runtime = Depends(get_runtime)) -> dict:
    return runtime.postprocessing_service().prepared.options(source_sha256, source_task_id)


@router.post('/api/v1/postprocessing/prepared-import', tags=['postprocessing'])
def import_prepared_records(payload: PreparedImportRequest,
                            session: Session = Depends(require_permission('postprocessing.write')),
                            runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(PostProcessingError):
        source_field = 'source_sha256' if payload.source_task_id is not None else 'source_task_id'
        return runtime.postprocessing_service().prepared.import_records(
            payload.model_dump(exclude={source_field}), session.user_id)


@router.post('/api/v1/postprocessing/prepared-dispersion', tags=['postprocessing'])
def save_prepared_dispersion(payload: PreparedDispersionRequest,
                            session: Session = Depends(require_permission('postprocessing.write')),
                            runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(PostProcessingError):
        return runtime.postprocessing_service().prepared.save_dispersion(
            payload.source_sha256, payload.expected_method_version_id, session.user_id)


@router.get("/api/v1/postprocessing/edt-records", tags=["postprocessing"],
            response_model=PostProcessingRecords, response_model_exclude_unset=True)
def list_postprocessing_edt_records(
    limit: int = Query(default=200, ge=1, le=500),
    _: Session = Depends(require_permission("postprocessing.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    return {"records": runtime.postprocessing_service().edt_records(limit)}


@router.get("/api/v1/postprocessing/recalculation-options", tags=["postprocessing"],
            response_model=PostProcessingRecalculationOptions, response_model_exclude_unset=True)
def get_postprocessing_recalculation_options(
    limit: int = Query(default=300, ge=1, le=500),
    page: Literal['all', 'results', 'samples', 'curves'] = 'all',
    before_result: int | None = Query(default=None, ge=1),
    before_sample: int | None = Query(default=None, ge=1),
    before_curve: int | None = Query(default=None, ge=1),
    focus_result: int | None = Query(default=None, ge=1),
    focus_run: int | None = Query(default=None, ge=1),
    method_version_id: int | None = Query(default=None, ge=1),
    calculation_profile: Literal['legacy_2_0_2', 'modern_v1'] | None = None,
    _: Session = Depends(require_permission("postprocessing.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(PostProcessingError):
        return runtime.postprocessing_service().recalculation_options(
            limit, page=page, before_result=before_result, before_sample=before_sample,
            before_curve=before_curve, focus_result=focus_result, focus_run=focus_run, method_version_id=method_version_id,
            calculation_profile=calculation_profile,
        )


@router.get("/api/v1/postprocessing/recalculation-curves/{snapshot_id}", tags=["postprocessing"],
            response_model=RecalculationCurveDetail, response_model_exclude_unset=True)
def get_recalculation_curve(
    snapshot_id: int,
    _: Session = Depends(require_permission("postprocessing.read")),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(PostProcessingError):
        return runtime.postprocessing_service().recalculation_curve(snapshot_id)


@router.post("/api/v1/postprocessing/recalculation-curves/{snapshot_id}/fit", tags=["postprocessing"],
             response_model=RecalculationCurveDetail, response_model_exclude_unset=True)
def fit_recalculation_curve(
    snapshot_id: int,
    payload: RecalculationCurveDraft,
    _: Session = Depends(require_permission("postprocessing.execute")),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(PostProcessingError):
        return runtime.postprocessing_service().recalculation_curve(snapshot_id, payload.model_dump())


@router.get("/api/v1/postprocessing/raw/{record_id}/interval", tags=["postprocessing"],
            response_model=PostProcessingInterval, response_model_exclude_unset=True)
def get_postprocessing_interval(
    record_id: str,
    ccd: int = Query(default=0, ge=0, le=255),
    start_frame: int = Query(default=1, ge=1, le=255),
    end_frame: int | None = Query(default=None, ge=1, le=255),
    phase: str = Query(default="burn"),
    session: Session = Depends(require_permission("postprocessing.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(PostProcessingError):
        result = runtime.postprocessing_service().interval(
            record_id, ccd=ccd, start_frame=start_frame, end_frame=end_frame, phase=phase
        )
    with runtime.database.write() as db:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json"
                ",created_at) VALUES (?, 'postprocessing.interval.view', 'postprocessing', NULL, "
                "?, ?)"
            ),
            (
                session.user_id,
                json.dumps(
                    {
                        "record_id": record_id,
                        "ccd": ccd,
                        "start_frame": start_frame,
                        "end_frame": end_frame,
                        "phase": phase,
                    },
                    ensure_ascii=False,
                ),
                utc_now(),
            ),
        )
    return result


@router.post("/api/v1/postprocessing/conversions", tags=["postprocessing"],
             response_model=PostProcessingConversion, response_model_exclude_unset=True)
def convert_postprocessing_edt(
    payload: PostProcessingConversionRequest,
    session: Session = Depends(require_permission("postprocessing.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(PostProcessingError):
        return runtime.postprocessing_service().convert_edt(payload.model_dump(), session.user_id)


@router.get("/api/v1/postprocessing/conversions", tags=["postprocessing"],
            response_model=PostProcessingConversions, response_model_exclude_unset=True)
def list_postprocessing_conversions(
    limit: int = Query(default=50, ge=1, le=200),
    _: Session = Depends(require_permission("postprocessing.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    return {"runs": runtime.postprocessing_service().conversions(limit)}


@router.post("/api/v1/postprocessing/recalculations", tags=["postprocessing"],
             response_model=PostProcessingRecalculation, response_model_exclude_unset=True)
def recalculate_postprocessing(
    payload: PostProcessingRecalculateRequest,
    session: Session = Depends(require_permission("postprocessing.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(PostProcessingError):
        return runtime.postprocessing_service().recalculate(payload.model_dump(), session.user_id)


@router.get("/api/v1/postprocessing/recalculations", tags=["postprocessing"],
            response_model=PostProcessingRecalculations, response_model_exclude_unset=True)
def list_postprocessing_recalculations(
    limit: int = Query(default=50, ge=1, le=200),
    _: Session = Depends(require_permission("postprocessing.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    return {"runs": runtime.postprocessing_service().recalculations(limit)}


@router.post("/api/v1/postprocessing/exports", tags=["postprocessing"],
             response_model=PostProcessingExport, response_model_exclude_unset=True)
def export_postprocessing_matrix(
    payload: PostProcessingExportRequest,
    session: Session = Depends(require_permission("postprocessing.export")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(PostProcessingError):
        return runtime.postprocessing_service().export(payload.model_dump(), session.user_id)


@router.get("/api/v1/postprocessing/exports", tags=["postprocessing"],
            response_model=PostProcessingExports, response_model_exclude_unset=True)
def list_postprocessing_exports(
    limit: int = Query(default=50, ge=1, le=200),
    _: Session = Depends(require_permission("postprocessing.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    return {"exports": runtime.postprocessing_service().exports(limit)}
