"""Analysis API boundary; business services retain their existing behavior."""

from __future__ import annotations
import base64
import binascii
import hashlib
import json
from typing import Any, Literal
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from ..schemas.analysis import (
    AnalysisRunCreate,
    AnalysisStartRequest,
    AnalysisStepRequest,
    AnalysisSampleNumbersFile,
    AnalysisSampleNumbersExport,
    AnalysisIntervention,
    AnalysisQcDecision,
    AnalysisCurveAction,
    AnalysisCurveFit,
    AnalysisCurvePublish,
    AnalysisMergeRequest,
    AnalysisCalibrationRequest,
    AnalysisCalibrationSearchRequest,
    ConcentrationPreviewRequest,
    AnalysisTimeSeriesRequest,
    AnalysisIntensityOutputRequest,
    AnalysisSpectrumPrintRequest,
)
from ..schemas.analysis_responses import (
    AnalysisCalibrationPreview,
    AnalysisIntensityDefaultsResponse,
    AnalysisLegacyImportResponse,
    AnalysisNumberFileResponse,
    AnalysisOptionsResponse,
    AnalysisRunResponse,
    AnalysisRunSummary,
    AnalysisSavedCalibration,
    AnalysisSpectrumResponse,
)
from ..schemas.spectrum_responses import CompletedSampleConcentrations, SpectrumPointCopy, SpectrumPointResponse
from ..auth import Session
from ..db import utc_now
from ..schemas.system import SettingsIntensityOutput,SettingsPatch
from ..modules.analysis import AnalysisError
from ..modules.methods import MethodDomainError
from ..modules.sample_queues import SampleQueueError, read_sample_numbers, write_sample_numbers
from ..modules.sample_workbook import MIME_TYPE as WORKBOOK_MIME_TYPE, read_sample_workbook, write_sample_workbook
from ..runtime import Runtime
from .dependencies import get_runtime, require_permission
from .deployment_access import require_activation
from .errors import http_error, translate_errors

router = APIRouter()


@router.get("/api/v1/analyses/completed-samples/{sample_id}/concentrations", tags=["analysis"],
            response_model=CompletedSampleConcentrations, response_model_exclude_unset=True)
def completed_sample_concentrations(sample_id: int,
                                    _: Session = Depends(require_permission("acquisition.read")),
                                    analysis: Session = Depends(require_permission("analysis.read")),
                                    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AnalysisError, MethodDomainError):
        return runtime.analysis_service().completed_sample_concentrations(sample_id)


@router.post("/api/v1/analyses/completed-samples/{sample_id}/concentrations", tags=["analysis"],
             response_model=CompletedSampleConcentrations, response_model_exclude_unset=True)
def preview_sample_concentrations(sample_id: int, payload: ConcentrationPreviewRequest,
                                  _: Session = Depends(require_permission("acquisition.read")),
                                  analysis: Session = Depends(require_permission("analysis.read")),
                                  *, runtime: Runtime = Depends(get_runtime)) -> dict:
    """按当前校线中心试算，不写入样品或分析记录。"""
    with translate_errors(AnalysisError, MethodDomainError):
        return runtime.analysis_service().completed_sample_concentrations(
            sample_id, centers={item.turn_index: item.positions for item in payload.turns})


RunStatus = Literal["draft", "running", "paused", "completed", "cancelled", "failed"]


def _validate_numbering_workbook(entries):
    for position, item in enumerate(entries, 1):
        has_name = item['name'].strip() not in {'', ','}
        if has_name != bool(item['repeats']):
            raise SampleQueueError('analysis_sample_numbering_invalid',
                                   f'第 {position} 个样号位置的编号和重复次数不匹配。有效样号至少重复 1 次，空样为 0 次',
                                   details={'position': position})


@router.post("/api/v1/analyses/sample-numbers/read", tags=["analysis"],
             response_model=AnalysisNumberFileResponse, response_model_exclude_unset=True)
def read_analysis_sample_numbers(payload: AnalysisSampleNumbersFile,
    _: Session = Depends(require_permission("analysis.execute"))) -> dict[str, Any]:
    try:
        content = base64.b64decode(payload.content_base64, validate=True)
        if payload.format == 'xlsx':
            entries, _ = read_sample_workbook(content, limit=200, normalize_standards=False)
            _validate_numbering_workbook(entries)
            return {'entries': entries}
        return {"entries": read_sample_numbers(content, payload.encoding)}
    except binascii.Error as exc:
        code = 'sample_workbook_invalid' if payload.format == 'xlsx' else 'sam_payload_invalid'
        raise HTTPException(422, detail={"code": code, "message": "无法读取样号文件"}) from exc
    except SampleQueueError as exc:
        raise http_error(exc) from exc


@router.post("/api/v1/analyses/sample-numbers/write", tags=["analysis"])
def write_analysis_sample_numbers(payload: AnalysisSampleNumbersExport,
    session: Session = Depends(require_permission("analysis.execute")),
    *, runtime: Runtime = Depends(get_runtime)) -> Response:
    entries = [item.model_dump() for item in payload.entries]
    try:
        if payload.format == 'sam':
            return Response(content=write_sample_numbers(entries), media_type="application/octet-stream")
        _validate_numbering_workbook(entries)
        content = write_sample_workbook(entries, normalize_standards=False)
    except SampleQueueError as exc:
        raise http_error(exc) from exc
    with runtime.database.write() as db:
        db.execute(
            "INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json,created_at) "
            "VALUES (?,'analysis.sample_numbers.xlsx_export','analysis',NULL,?,?)",
            (session.user_id, json.dumps({'sha256': hashlib.sha256(content).hexdigest(), 'records': len(entries)}),
             utc_now()),
        )
    return Response(content, media_type=WORKBOOK_MIME_TYPE,
                    headers={'Content-Disposition': 'attachment; filename="analysis-sample-numbers.xlsx"'})


@router.post('/api/v1/analyses/runs/{run_id}/intensity-output', tags=['analysis'])
def output_intensity(run_id: int,payload: AnalysisIntensityOutputRequest,
    session: Session = Depends(require_permission('analysis.read')), *,runtime: Runtime=Depends(get_runtime)) -> dict:
    if payload.print_intensity and 'analysis.print' not in session.permissions:
        raise HTTPException(403,detail={'code':'permission_denied','message':'需要强度打印权限'})
    if payload.save_positions and 'methods.write' not in session.permissions:
        raise HTTPException(403,detail={'code':'permission_denied','message':'保存校正波长需要方法编辑权限'})
    try:return runtime.analysis_service().intensity_output(run_id,payload.model_dump(),session.user_id)
    except AnalysisError as exc:raise http_error(exc) from exc
    except MethodDomainError as exc:raise http_error(exc) from exc
    except ValueError as exc:raise HTTPException(422,detail={'code':'analysis_intensity_output_failed','message':str(exc)}) from exc


@router.get('/api/v1/analyses/printers', tags=['analysis'])
def intensity_printers(_: Session = Depends(require_permission('analysis.read'))) -> dict:
    from ..printing import SystemPrinters
    return {'printers': SystemPrinters().printers()}


@router.put('/api/v1/analyses/intensity-output/defaults', tags=['analysis'],
            response_model=AnalysisIntensityDefaultsResponse, response_model_exclude_unset=True)
def save_intensity_defaults(payload: SettingsIntensityOutput,session:Session=Depends(require_permission('analysis.execute')),*,runtime:Runtime=Depends(get_runtime)) -> dict:
    return runtime.service.update_settings(SettingsPatch(intensity_output=payload),session.user_id)['intensity_output']


@router.get('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/calibration', tags=['analysis'],
            response_model=AnalysisCalibrationPreview, response_model_exclude_unset=True)
def preview_daily_calibration(run_id: int, sample_position: int,
    _: Session = Depends(require_permission('analysis.read')), runtime: Runtime = Depends(get_runtime),
    scope: Literal['reference', 'all'] = 'all', measurement_passes: int | None = Query(default=None, ge=1, le=64)) -> dict:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().calibration_preview(
            run_id, sample_position, scope=scope, measurement_passes=measurement_passes)


@router.post('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/calibration/preview', tags=['analysis'],
             response_model=AnalysisCalibrationPreview, response_model_exclude_unset=True)
def preview_calibration_from_current_points(run_id: int, sample_position: int, payload: AnalysisCalibrationSearchRequest,
    _: Session = Depends(require_permission('analysis.read')), runtime: Runtime = Depends(get_runtime),
    scope: Literal['reference', 'all'] = 'all', measurement_passes: int | None = Query(default=None, ge=1, le=64)) -> dict:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().calibration_preview(
            run_id, sample_position, scope=scope, measurement_passes=measurement_passes, search_points=payload.search_points)


@router.post('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/calibration', tags=['analysis'],
             response_model=AnalysisSavedCalibration, response_model_exclude_unset=True)
def save_daily_calibration(run_id: int, sample_position: int, payload: AnalysisCalibrationRequest,
    session: Session = Depends(require_permission('methods.write')),
    _: Session = Depends(require_permission('analysis.read')), runtime: Runtime = Depends(get_runtime)) -> dict:
    from ..modules.methods import MethodDomainError
    try:
        return runtime.analysis_service().save_calibration(run_id, sample_position, session.user_id, **payload.model_dump())
    except (AnalysisError, MethodDomainError) as exc:
        raise http_error(exc) from exc


@router.post('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/time-series', tags=['analysis'])
def export_line_time_series(run_id: int, sample_position: int, payload: AnalysisTimeSeriesRequest,
    session: Session = Depends(require_permission('analysis.read')), runtime: Runtime = Depends(get_runtime)) -> Response:
    with translate_errors(AnalysisError):
        content, digest = runtime.analysis_service().export_time_series(run_id, sample_position, runtime.acquisition_service(), payload.include_mean, session.user_id)
    return Response(content, media_type='text/csv', headers={'Content-Disposition': f'attachment; filename="analysis-{run_id}-time-series.csv"', 'X-Content-SHA256': digest})


@router.get("/api/v1/analyses/options", tags=["analysis"],
             response_model=AnalysisOptionsResponse, response_model_exclude_unset=True)
def analysis_options(
    _: Session = Depends(require_permission("analysis.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    settings=runtime.service.get_settings()
    return {**runtime.analysis_service().options(),'preferences':settings['analysis'],'intensity_output_defaults':settings['intensity_output']}




@router.get("/api/v1/analyses/run-summaries", tags=["analysis"], response_model=list[AnalysisRunSummary])
def list_analysis_run_summaries(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None, ge=1, le=2**63 - 1),
    _: Session = Depends(require_permission("analysis.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict[str, Any]]:
    return runtime.analysis_service().run_summaries(limit, before_id=before_id)


@router.get("/api/v1/analyses/runs", tags=["analysis"],
             response_model=list[AnalysisRunResponse], response_model_exclude_unset=True)
def list_analysis_runs(
    limit: int = Query(default=50, ge=1, le=200),
    _: Session = Depends(require_permission("analysis.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict[str, Any]]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().list_runs(limit)


@router.post("/api/v1/analyses/runs", status_code=201, tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def create_analysis_run(
    payload: AnalysisRunCreate,
    session: Session = Depends(require_permission("analysis.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.messages.task(runtime.analysis_service().create_run(payload.model_dump(mode="json"), session.user_id), source='analysis', category='analysis')


@router.get("/api/v1/analyses/runs/{run_id}", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def get_analysis_run(
    run_id: int, _: Session = Depends(require_permission("analysis.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().run(run_id)


@router.post("/api/v1/analyses/runs/{run_id}/start", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def start_analysis_run(
    run_id: int,
    payload: AnalysisStartRequest | None = None,
    session: Session = Depends(require_permission("analysis.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    require_activation(runtime)
    with translate_errors(AnalysisError):
        calibration = payload.calibration.model_dump(exclude_none=True) if payload and payload.calibration else None
        return runtime.messages.task(runtime.analysis_service().start(
            run_id, session.user_id, calibration=calibration, require_calibration=True,
            log_measurement=runtime.service.get_settings()['analysis']['log_analysis']), source='analysis', category='analysis')


@router.post("/api/v1/analyses/runs/{run_id}/step", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def step_analysis_run(
    run_id: int,
    payload: AnalysisStepRequest | None = None,
    session: Session = Depends(require_permission("analysis.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    observation = payload or AnalysisStepRequest()
    if (observation.monitor or observation.observed_checkpoint_id is not None) and 'analysis.intervene' not in session.permissions:
        raise HTTPException(403, detail={'code': 'permission_denied', 'message': '需要慢进人工干预权限'})
    # Keep the settings connection open (no read transaction) across the
    # measurement and log writes so SQLite need not close/reopen the WAL for each.
    with translate_errors(AnalysisError), runtime.database.read() as db:
        return runtime.messages.task(runtime.analysis_service().step(run_id, session.user_id,
            monitor=observation.monitor, observed_checkpoint_id=observation.observed_checkpoint_id,
            log_measurement=runtime.service.get_settings(connection=db)['analysis']['log_analysis']),
            source='analysis', category='analysis')


@router.post("/api/v1/analyses/runs/{run_id}/intervene", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def intervene_analysis_run(
    run_id: int,
    payload: AnalysisIntervention,
    session: Session = Depends(require_permission("analysis.intervene")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.messages.task(runtime.analysis_service().intervene(
            run_id, payload.action, payload.adjusted_position, payload.reason, session.user_id,
            checkpoint_id=payload.checkpoint_id,
            log_measurement=runtime.service.get_settings()['analysis']['log_analysis']), source='analysis', category='analysis')


@router.post("/api/v1/analyses/runs/{run_id}/cancel", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def cancel_analysis_run(
    run_id: int,
    session: Session = Depends(require_permission("analysis.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.messages.task(runtime.analysis_service().cancel(run_id, session.user_id), source='analysis', category='analysis')


@router.post("/api/v1/analyses/runs/{run_id}/quality/recalculate", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def recalculate_analysis_quality(
    run_id: int,
    session: Session = Depends(require_permission("analysis.quality")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().build_quality(run_id, session.user_id)


@router.post("/api/v1/analyses/runs/{run_id}/quality/decisions", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def decide_analysis_quality(
    run_id: int,
    payload: AnalysisQcDecision,
    session: Session = Depends(require_permission("analysis.quality")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().decide_quality(run_id, payload.model_dump(mode="json"), session.user_id)


@router.post("/api/v1/analyses/runs/{run_id}/curves/{line_id}/actions", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def apply_analysis_curve_action(
    run_id: int,
    line_id: str,
    payload: AnalysisCurveAction,
    session: Session = Depends(require_permission("analysis.curve")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().curve_action(
            run_id, line_id, payload.model_dump(mode="json"), session.user_id
        )


@router.post("/api/v1/analyses/runs/{run_id}/curves/{line_id}/fit", status_code=201, tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def fit_analysis_curve(
    run_id: int,
    line_id: str,
    payload: AnalysisCurveFit,
    session: Session = Depends(require_permission("analysis.curve")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().fit_standard_curve(
            run_id, line_id, payload.model_dump(mode="json"), session.user_id
        )


@router.post("/api/v1/analyses/runs/{run_id}/curves/{line_id}/publish", tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def publish_analysis_curve(
    run_id: int,
    line_id: str,
    payload: AnalysisCurvePublish,
    session: Session = Depends(require_permission("analysis.curve")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().publish_standard_curve(
            run_id, line_id, payload.curve_snapshot_id, payload.reason, session.user_id
        )


@router.post("/api/v1/analyses/runs/{run_id}/results/merge", status_code=201, tags=["analysis"],
             response_model=AnalysisRunResponse, response_model_exclude_unset=True)
def merge_analysis_results(
    run_id: int,
    payload: AnalysisMergeRequest,
    session: Session = Depends(require_permission("analysis.curve")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().merge_results(run_id, payload.reason, session.user_id)


@router.get(
    "/api/v1/analyses/runs/{run_id}/curves/{curve_snapshot_id}/preview", response_class=HTMLResponse, tags=["analysis"]
)
def preview_analysis_curve(
    run_id: int,
    curve_snapshot_id: int,
    mode: str = Query(default="image", pattern="^(image|text)$"),
    session: Session = Depends(require_permission("analysis.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> HTMLResponse:
    with translate_errors(AnalysisError):
        return HTMLResponse(
            runtime.analysis_service().curve_preview(run_id, curve_snapshot_id, mode, session.user_id),
            headers={"Cache-Control": "no-store", "X-Curve-Snapshot-Id": str(curve_snapshot_id)},
        )


@router.post("/api/v1/analyses/runs/{run_id}/curves/{curve_snapshot_id}/print", tags=["analysis"])
def print_analysis_curve(
    run_id: int,
    curve_snapshot_id: int,
    mode: str = Query(default="image", pattern="^(image|text)$"),
    session: Session = Depends(require_permission("analysis.print")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    with translate_errors(AnalysisError):
        content, metadata = runtime.analysis_service().print_curve(run_id, curve_snapshot_id, mode, session.user_id)
        filename = quote(f"analysis-{run_id}-curve-{curve_snapshot_id}-{mode}.pdf")
        return Response(
            content=content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                "X-Print-Job-Id": str(metadata["job_id"]),
                "X-Content-SHA256": metadata["sha256"],
            },
        )


@router.post("/api/v1/analyses/legacy-sources", tags=["analysis"],
             response_model=AnalysisLegacyImportResponse, response_model_exclude_unset=True)
def import_legacy_analysis_sources(
    record_ids: list[int],
    method_version_id: int = Query(gt=0),
    session: Session = Depends(require_permission("analysis.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().import_legacy_sources(record_ids, method_version_id, session.user_id)


def observation_exposure(start: int | None, end: int | None) -> tuple[int, int] | None:
    if start is None and end is None:
        return None
    if start is None or end is None or end < start:
        raise HTTPException(status_code=422, detail='请选择有效的观察曝光区间')
    return start, end


@router.get('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}', tags=['analysis'],
            response_model=AnalysisSpectrumResponse, response_model_exclude_unset=True)
def analysis_spectrum(
    run_id: int, sample_position: int,
    line_id: str | None = Query(default=None, min_length=1, max_length=100),
    band_position: int | None = Query(default=None, ge=0),
    exposure_start: int | None = Query(default=None, ge=1),
    exposure_end: int | None = Query(default=None, ge=1),
    _: Session = Depends(require_permission('analysis.read')), *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    with translate_errors(AnalysisError):
        return runtime.analysis_service().spectrum(run_id, sample_position, runtime.acquisition_service(), line_id,
            band_position=band_position, observation_interval=observation_exposure(exposure_start, exposure_end))


@router.post('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/print', tags=['analysis'])
def print_analysis_spectrum(run_id: int, sample_position: int, payload: AnalysisSpectrumPrintRequest,
    session: Session = Depends(require_permission('analysis.print')), *, runtime: Runtime = Depends(get_runtime)) -> Response:
    from ..modules.spectrum_pdf import render_spectrum_pdf
    if payload.x_min >= payload.x_max or payload.y_min >= payload.y_max:
        raise HTTPException(status_code=422, detail='请选择有效的谱图打印范围')
    with translate_errors(AnalysisError):
        service = runtime.analysis_service()
        interval = observation_exposure(payload.exposure_start, payload.exposure_end)
        spectrum = service.spectrum(run_id, sample_position, runtime.acquisition_service(), payload.line_id,
                                    band_position=payload.band_position, observation_interval=interval)
        if payload.band_position is not None:
            band = spectrum['bands'][payload.band_position] if payload.band_position < len(spectrum['bands']) else None
            if band is not None and band['ccd_index'] != payload.ccd:
                raise AnalysisError('analysis_ccd_invalid', '打印谱带与CCD不匹配')
        else:
            matching = [item for item in spectrum['bands'] if item['ccd_index'] == payload.ccd]
            band = matching[0] if len(matching) == 1 else None
        if band is None:
            raise AnalysisError('analysis_ccd_invalid', '所选 CCD 不在当前分析样品中')
        # Print exactly the verified, exposure-normalized values used by the analysis view.
        curve = {'id': f'analysis:{run_id}:{sample_position}', 'label': spectrum['sample_name'],
                 'color': '#f12222', 'priority': True,
                 'points': [(index + 1, value) for index, value in enumerate(band['mean_points'])]}
        content, metadata = render_spectrum_pdf([curve], curve['id'], 'mean', payload.ccd, 0, 0,
            payload.x_min, payload.x_max, payload.y_min, payload.y_max, layers=['grayscale', 'curve'])
        service.record_observation_print(run_id, {'output': 'analysis-spectrum', 'sample_position': sample_position,
            'ccd': payload.ccd, 'turn_index': band.get('turn_index'), 'angle_deg': band.get('angle_deg'), 'line_id': payload.line_id,
            'exposure_interval': spectrum['exposure_interval'], 'mean_sha256': band['mean_sha256'], **metadata}, session.user_id)
        return Response(content, media_type='application/pdf', headers={
            'Content-Disposition': f'attachment; filename="analysis-{run_id}-sample-{sample_position + 1}.pdf"'})


def _analysis_point_details(runtime: Runtime, run_id: int, sample_position: int, ccd: int, point: int | None,
                            band_position: int | None = None, reference_offset_points: int | None = None) -> dict:
    from ..modules.spectrum_viewer import SpectrumViewerError
    try:
        spectrum = runtime.analysis_service().spectrum(run_id, sample_position, runtime.acquisition_service(),
                                                       reference_offset_points=reference_offset_points)
        bands = spectrum['bands']
        if band_position is None:
            band_position = next((index for index, band in enumerate(bands) if band['ccd_index'] == ccd), -1)
        if not 0 <= band_position < len(bands) or bands[band_position]['ccd_index'] != ccd:
            raise AnalysisError('analysis_ccd_invalid', '所选 CCD 不在当前分析样品中')
        projection = {'wavelengths_nm': bands[band_position]['wavelengths_nm']} if spectrum.get('legacy_reference') else {}
        return runtime.spectrum_viewer_service().point_details(f"sample:{spectrum['acquisition_sample_id']}",
                                                              ccd=band_position, point=point, **projection)
    except SpectrumViewerError as exc:
        raise AnalysisError(exc.code, exc.message, status_code=exc.status_code) from exc


@router.get('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/point-details', tags=['analysis'],
             response_model=SpectrumPointResponse, response_model_exclude_unset=True)
def analysis_point_details(run_id: int, sample_position: int, ccd: int = Query(ge=0), point: int = Query(ge=0), all_points: bool = False,
    band_position: int | None = Query(default=None, ge=0),
    reference_offset_points: int | None = Query(default=None, ge=-4096, le=4096),
    _: Session = Depends(require_permission('analysis.read')), *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AnalysisError):
        return _analysis_point_details(runtime, run_id, sample_position, ccd, None if all_points else point, band_position,
                                       reference_offset_points)


@router.post('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/point-details/copy', tags=['analysis'],
             response_model=SpectrumPointCopy, response_model_exclude_unset=True)
def copy_analysis_point_details(run_id: int, sample_position: int, ccd: int = Query(ge=0), point: int = Query(ge=0),
    band_position: int | None = Query(default=None, ge=0),
    reference_offset_points: int | None = Query(default=None, ge=-4096, le=4096),
    orientation: str = Query(pattern='^(vertical|horizontal)$'), session: Session = Depends(require_permission('analysis.print')),
    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    from ..modules.spectrum_viewer import point_details_text
    with translate_errors(AnalysisError):
        details = _analysis_point_details(runtime, run_id, sample_position, ccd, point, band_position, reference_offset_points)
        text = point_details_text(details, orientation)
        runtime.analysis_service().record_observation_export(run_id,
            {'sample_position': sample_position, 'ccd': ccd, 'point': point,
             'orientation': orientation, 'sha256': details['sha256'], 'output': 'clipboard'}, session.user_id)
        return {'text': text, 'sha256': details['sha256']}


@router.post('/api/v1/analyses/runs/{run_id}/spectra/{sample_position}/point-details/print', tags=['analysis'])
def print_analysis_point_details(run_id: int, sample_position: int, ccd: int = Query(ge=0), point: int = Query(ge=0),
    band_position: int | None = Query(default=None, ge=0),
    reference_offset_points: int | None = Query(default=None, ge=-4096, le=4096),
    session: Session = Depends(require_permission('analysis.print')), *, runtime: Runtime = Depends(get_runtime)) -> Response:
    from ..modules.spectrum_pdf import render_point_details_pdf
    with translate_errors(AnalysisError):
        details = _analysis_point_details(runtime, run_id, sample_position, ccd, point, band_position, reference_offset_points)
        content = render_point_details_pdf(details)
        runtime.analysis_service().record_observation_print(run_id,
            {'output': 'raw-point-details', 'sample_position': sample_position, 'ccd': ccd, 'point': point, 'sha256': details['sha256']}, session.user_id)
        return Response(content, media_type='application/pdf', headers={'Content-Disposition': f'attachment; filename="analysis-{run_id}-point-{point + 1}.pdf"'})
