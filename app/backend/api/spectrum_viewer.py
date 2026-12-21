"""Spectrum Viewer API boundary; business services retain their existing behavior."""

from __future__ import annotations
import json
from typing import Literal
from typing import Any
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from ..db import utc_now
from ..schemas.spectrum_viewer import (
    SpectrumCalibrationRequest,
    SpectrumPrintRequest,
    SpectrumSampleNumbersRequest,
)
from ..schemas.spectrum_responses import (
    SpectrumCalibrationResponse,
    SpectrumConcentrationPreview,
    SpectrumDisplayProfile,
    SpectrumFileSummary,
    SpectrumPointCopy,
    SpectrumPointResponse,
    SpectrumPrintResponse,
    SpectrumRecordResponse,
    SpectrumRecordSummary,
    SpectrumSampleNumbersResponse,
    SpectrumWorkbenchCalibrationResponse,
)
from ..auth import Session
from ..modules.spectrum_viewer import SpectrumViewerError
from ..printing import output_spectrum
from ..runtime import Runtime
from .dependencies import get_runtime, require_permission
from .errors import translate_errors
from .spectrum_output import spectrum_print_response

router = APIRouter()


@router.get('/api/v1/spectra/display-profiles', tags=['spectra'],
             response_model=list[SpectrumDisplayProfile], response_model_exclude_unset=True)
def display_profiles(_: Session = Depends(require_permission('spectra.read')), *, runtime: Runtime = Depends(get_runtime)) -> list[dict]:
    display=runtime.service.get_settings()['display']
    return [{'id':0,'name':'软件设置','screen_width_mm':display['screen_width_mm'],'screen_resolution_px':display['screen_resolution_px']},*[{key:p[key] for key in ('id','name','screen_width_mm','screen_resolution_px')}
            for p in runtime.devices_service().profiles() if p['enabled']]]


@router.get("/api/v1/spectra/records", tags=["spectra"],
             response_model=list[SpectrumRecordSummary], response_model_exclude_unset=True)
def list_spectrum_records(
    kind: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=1000),
    angle_deg: float | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    query: str = Query(default="", max_length=200),
    scope: str = Query(default="all"),
    group: str = Query(default="", max_length=128),
    _: Session = Depends(require_permission("spectra.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict]:
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().list(
            kind=kind, limit=limit, angle_deg=angle_deg, offset=offset, query=query, scope=scope, group=group
        )


@router.get('/api/v1/spectra/files', tags=['spectra'],
             response_model=list[SpectrumFileSummary], response_model_exclude_unset=True)
def list_spectrum_files(scope: str = Query(default='all'), kind: str = Query(default='all'), query: str = Query(default='', max_length=200),
                        angle_deg: float | None = Query(default=None), _: Session = Depends(require_permission('spectra.read')),
                        *, runtime: Runtime = Depends(get_runtime)) -> list[dict]:
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().files(scope=scope, kind=kind, query=query, angle_deg=angle_deg)


@router.get('/api/v1/spectra/sample-numbers', tags=['spectra'],
             response_model=SpectrumSampleNumbersResponse, response_model_exclude_unset=True)
def get_spectrum_sample_numbers(
    group: str = Query(min_length=1, max_length=128),
    _: Session = Depends(require_permission('spectra.read')),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().sample_numbers(group)


@router.put('/api/v1/spectra/sample-numbers', tags=['spectra'],
             response_model=SpectrumSampleNumbersResponse, response_model_exclude_unset=True)
def save_spectrum_sample_numbers(
    payload: SpectrumSampleNumbersRequest,
    group: str = Query(min_length=1, max_length=128),
    _: Session = Depends(require_permission('spectra.read')),
    session: Session = Depends(require_permission('samples.write')),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().save_sample_numbers(
            group, payload.revision, [entry.model_dump() for entry in payload.entries], session.user_id,
            preserve_remaining=payload.preserve_remaining,
        )


def _audit_views(runtime, session, record_ids, **options):
    with runtime.database.write() as db:
        db.executemany(
            "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, details_json, created_at) "
            "VALUES (?, 'spectrum.view', 'spectrum', NULL, ?, ?)",
            [(session.user_id, json.dumps({"record_id": key, **options}, ensure_ascii=False), utc_now())
             for key in record_ids],
        )


def _pack_columns(result):
    # Raw summaries always have contiguous, zero-based point indices.
    # Transport the original numbers, including null wavelengths, verbatim.
    band = result.pop("ccd")
    points = band["points"]
    result["ccd_columns"] = {
        "index": band["index"], "position": band["position"],
        "steps": [point["step"] for point in points],
        "wavelengths_nm": [point["wavelength_nm"] for point in points],
        "values": [point["value"] for point in points],
    }
    return result


@router.get("/api/v1/spectra/overlay", tags=["spectra"],
            response_model=list[SpectrumRecordResponse], response_model_exclude_unset=True)
def get_overlay(
    record_ids: list[str] = Query(min_length=2, max_length=8),
    ccd: int = Query(default=0, ge=0, le=255),
    line: int = Query(default=0, ge=0, le=4095),
    exposure_start: int | None = Query(default=None, ge=1, le=255),
    exposure_end: int | None = Query(default=None, ge=1, le=255),
    method_version_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(require_permission("spectra.read")),
    *, runtime: Runtime = Depends(get_runtime),
) -> list[dict]:
    options = dict(ccd=ccd, line=line, detail="summary", phase="burn", frame=0,
                   exposure_start=exposure_start, exposure_end=exposure_end,
                   intensity_mode="legacy_2_0_2", reference_offset_points=0)
    with translate_errors(SpectrumViewerError):
        records = runtime.spectrum_viewer_service().overlay(record_ids, method_version_id=method_version_id, **options)
    _audit_views(runtime, session, record_ids, **options)
    return [_pack_columns(record) for record in records]


@router.get("/api/v1/spectra/{record_id}", tags=["spectra"],
             response_model=SpectrumRecordResponse, response_model_exclude_unset=True)
def get_spectrum_record(
    record_id: str,
    ccd: int = Query(default=0, ge=0, le=255),
    line: int = Query(default=0, ge=0, le=4095),
    detail: str = Query(default="summary"),
    metadata_only: bool = Query(default=False),
    point_columns: bool = Query(default=False),
    phase: str = Query(default="burn"),
    frame: int = Query(default=0, ge=0, le=255),
    exposure_start: int | None = Query(default=None, ge=1, le=255),
    exposure_end: int | None = Query(default=None, ge=1, le=255),
    intensity_mode: str = Query(default="stored"),
    reference_offset_points: int = Query(default=0, ge=-100000, le=100000),
    method_version_id: int | None = Query(default=None, ge=1),
    session: Session = Depends(require_permission("spectra.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SpectrumViewerError):
        result = runtime.spectrum_viewer_service().get(
            record_id,
            ccd=ccd,
            line=line,
            detail=detail,
            phase=phase,
            frame=frame,
            exposure_start=exposure_start,
            exposure_end=exposure_end,
            intensity_mode=intensity_mode,
            reference_offset_points=reference_offset_points,
            method_version_id=method_version_id,
        )
    _audit_views(runtime, session, [record_id], ccd=ccd, line=line, detail=detail, phase=phase,
                 frame=frame, exposure_start=exposure_start, exposure_end=exposure_end,
                 intensity_mode=intensity_mode, reference_offset_points=reference_offset_points)
    if metadata_only and detail == "summary":
        result.pop("ccd", None)
    elif point_columns and detail == "summary" and record_id.startswith("raw:"):
        return _pack_columns(result)
    return result


@router.get('/api/v1/spectra/{record_id}/calibration', tags=['spectra'],
             response_model=SpectrumCalibrationResponse, response_model_exclude_unset=True)
def spectrum_calibration(
    record_id: str,
    scope: Literal['reference', 'all'],
    ccd: int = Query(default=0, ge=0, le=255),
    exposure_start: int | None = Query(default=None, ge=1, le=255),
    exposure_end: int | None = Query(default=None, ge=1, le=255),
    _: Session = Depends(require_permission('spectra.read')),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    interval = calibration_interval(exposure_start, exposure_end)
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().calibrate(record_id, ccd, scope, interval)


def calibration_interval(start: int | None, end: int | None) -> tuple[int, int] | None:
    if (start is None) != (end is None) or (start is not None and end is not None and start > end):
        raise HTTPException(422, detail={'code': 'spectrum_exposure_invalid', 'message': '曝光区间无效'})
    return (start, end) if start is not None and end is not None else None


@router.post('/api/v1/spectra/{record_id}/calibration', tags=['spectra'],
             response_model=SpectrumWorkbenchCalibrationResponse, response_model_exclude_unset=True)
def calibrate_spectrum_workbench(
    record_id: str,
    payload: SpectrumCalibrationRequest,
    _: Session = Depends(require_permission('spectra.read')),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    interval = calibration_interval(payload.exposure_start, payload.exposure_end)
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().calibrate(
            record_id, payload.ccd, payload.scope, interval, prior_positions=payload.prior_positions,
            method_version_id=payload.method_version_id
        )


@router.get("/api/v1/spectra/{record_id}/concentrations", tags=["spectra"],
             response_model=SpectrumConcentrationPreview, response_model_exclude_unset=True)
def spectrum_concentrations(
    record_id: str, _: Session = Depends(require_permission("spectra.read")),
    *, runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().concentrations(record_id)


@router.get("/api/v1/spectra/{record_id}/point-details", tags=["spectra"],
             response_model=SpectrumPointResponse, response_model_exclude_unset=True)
def spectrum_point_details(record_id: str, ccd: int = Query(default=0, ge=0, le=255),
    reference_offset_points: int = Query(default=0, ge=-100000, le=100000),
    point: int = Query(ge=0, le=100000), all_points: bool = False, session: Session = Depends(require_permission("spectra.read")),
    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(SpectrumViewerError):
        return runtime.spectrum_viewer_service().point_details(record_id, ccd=ccd, point=None if all_points else point, reference_offset_points=reference_offset_points)


@router.post("/api/v1/spectra/{record_id}/point-details/copy", tags=["spectra"],
             response_model=SpectrumPointCopy, response_model_exclude_unset=True)
def copy_spectrum_point_details(record_id: str, ccd: int = Query(default=0, ge=0, le=255),
    reference_offset_points: int = Query(default=0, ge=-100000, le=100000),
    point: int = Query(ge=0, le=100000), orientation: str = Query(pattern='^(vertical|horizontal)$'),
    session: Session = Depends(require_permission('spectra.export')), *, runtime: Runtime = Depends(get_runtime)) -> dict:
    from ..modules.spectrum_viewer import point_details_text
    with translate_errors(SpectrumViewerError):
        details = runtime.spectrum_viewer_service().point_details(record_id, ccd=ccd, point=point, reference_offset_points=reference_offset_points)
        text = point_details_text(details, orientation)
    with runtime.database.write() as db:
        db.execute("INSERT INTO audit_events(actor_user_id,action,target_type,details_json,created_at) VALUES (?,'spectrum.export','spectrum',?,?)",
            (session.user_id, json.dumps({'record_id': record_id, 'ccd': ccd, 'point': point,
                'orientation': orientation, 'detail_sha256': details['sha256'], 'output': 'clipboard'}), utc_now()))
    return {'text': text, 'sha256': details['sha256']}


@router.post("/api/v1/spectra/{record_id}/point-details/print", tags=["spectra"])
def print_spectrum_point_details(record_id: str, ccd: int = Query(default=0, ge=0, le=255),
    reference_offset_points: int = Query(default=0, ge=-100000, le=100000),
    point: int = Query(ge=0, le=100000), session: Session = Depends(require_permission("spectra.export")),
    *, runtime: Runtime = Depends(get_runtime)) -> Response:
    from ..modules.spectrum_pdf import render_point_details_pdf
    with translate_errors(SpectrumViewerError):
        details = runtime.spectrum_viewer_service().point_details(record_id, ccd=ccd, point=point, reference_offset_points=reference_offset_points)
        content = render_point_details_pdf(details)
    with runtime.database.write() as db:
        db.execute("INSERT INTO audit_events(actor_user_id,action,target_type,details_json,created_at) VALUES (?,'spectrum.print','spectrum',?,?)",
                   (session.user_id, json.dumps({"record_id": record_id, "ccd": ccd, "point": point,
                                                "detail_sha256": details["sha256"], "output": "point-details-pdf"}), utc_now()))
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="point-{record_id.replace(":", "-")}-{point + 1}.pdf"'})


@router.get("/api/v1/spectra/{record_id}/export", tags=["spectra"])
def export_spectrum_record(
    record_id: str,
    ccd: int = Query(default=0, ge=0, le=255),
    line: int = Query(default=0, ge=0, le=4095),
    detail: str = Query(default="summary"),
    phase: str = Query(default="burn"),
    frame: int = Query(default=0, ge=0, le=255),
    exposure_start: int | None = Query(default=None, ge=1, le=255),
    exposure_end: int | None = Query(default=None, ge=1, le=255),
    intensity_mode: str = Query(default="stored"),
    reference_offset_points: int = Query(default=0, ge=-100000, le=100000),
    x_min: float | None = Query(default=None),
    x_max: float | None = Query(default=None),
    reference_shift: float = Query(default=0.0),
    session: Session = Depends(require_permission("spectra.export")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    with translate_errors(SpectrumViewerError):
        content, digest, point_count = runtime.spectrum_viewer_service().export_csv(
            record_id,
            ccd=ccd,
            line=line,
            detail=detail,
            phase=phase,
            frame=frame,
            exposure_start=exposure_start,
            exposure_end=exposure_end,
            intensity_mode=intensity_mode,
            reference_offset_points=reference_offset_points,
            x_min=x_min,
            x_max=x_max,
            reference_shift=reference_shift,
        )
    with runtime.database.write() as db:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                "details_json, created_at) VALUES (?, 'spectrum.export', 'spectrum', NULL, ?, ?)"
            ),
            (
                session.user_id,
                json.dumps(
                    {
                        "record_id": record_id,
                        "ccd": ccd,
                        "line": line,
                        "visible_x_min": x_min,
                        "visible_x_max": x_max,
                        "reference_shift": reference_shift,
                        "intensity_mode": intensity_mode,
                        "point_count": point_count,
                        "sha256": digest,
                    },
                    ensure_ascii=False,
                ),
                utc_now(),
            ),
        )
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="spectrum-{quote(record_id, safe="")}.csv"',
            "X-Content-SHA256": digest,
        },
    )


@router.post("/api/v1/spectra/{record_id}/print", tags=["spectra"],
             response_model=SpectrumPrintResponse, response_model_exclude_unset=True)
def audit_spectrum_print(
    record_id: str,
    payload: SpectrumPrintRequest,
    session: Session = Depends(require_permission("spectra.export")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    if payload.visible_x_min > payload.visible_x_max or payload.visible_y_min > payload.visible_y_max:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "spectrum_visible_range_invalid",
                "message": "visible ranges must be ordered",
                "details": {},
            },
        )
    with translate_errors(SpectrumViewerError):
        runtime.spectrum_viewer_service().get(record_id, ccd=payload.ccd, line=payload.line)
    details = {"record_id": record_id, **payload.model_dump(mode="json")}
    with runtime.database.write() as db:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                "details_json, created_at) VALUES (?, 'spectrum.print', 'spectrum', NULL, ?, ?)"
            ),
            (session.user_id, json.dumps(details, ensure_ascii=False), utc_now()),
        )
    return {
        "status": "ready",
        "visible_range": {
            "x_min": payload.visible_x_min,
            "x_max": payload.visible_x_max,
            "y_min": payload.visible_y_min,
            "y_max": payload.visible_y_max,
        },
    }


@router.post("/api/v1/spectra/{record_id}/print-pdf", tags=["spectra"])
def print_spectrum_pdf(
    record_id: str,
    payload: SpectrumPrintRequest,
    session: Session = Depends(require_permission("spectra.export")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    if payload.capture_turn_index is not None and 'acquisition.read' not in session.permissions:
        raise HTTPException(403, '没有读取摄谱记录的权限')
    with translate_errors(SpectrumViewerError):
        content, result = runtime.spectrum_viewer_service().render_visible_pdf(
            record_id,
            selected_record_ids=payload.selected_record_ids,
            ccd=payload.ccd,
            line=payload.line,
            mode=payload.mode,
            reference_shift=payload.reference_shift,
            reference_offset_points=payload.reference_offset_points,
            visible_x_min=payload.visible_x_min,
            visible_x_max=payload.visible_x_max,
            visible_y_min=payload.visible_y_min,
            visible_y_max=payload.visible_y_max,
            visible_x_axis=payload.visible_x_axis,
            capture_turn_index=payload.capture_turn_index,
            frame_phase=payload.frame_phase,
            frame_index=payload.frame_index,
            exposure_start=payload.exposure_start,
            exposure_end=payload.exposure_end,
            priority_record_id=payload.priority_record_id,
            print_scope=payload.print_scope,
            print_layers=payload.print_layers,
            print_scale=payload.print_scale,
            paper=payload.paper,
            intensity_mode=payload.intensity_mode,
        )
    output = output_spectrum(content, payload.printer_name)
    details = {
        "record_id": record_id,
        **payload.model_dump(mode="json"),
        **result,
        "bytes": len(content),
        "output": output,
    }
    with runtime.database.write() as db:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                "details_json, created_at) VALUES (?, 'spectrum.print', 'spectrum', NULL, ?, ?)"
            ),
            (session.user_id, json.dumps(details, ensure_ascii=False), utc_now()),
        )
    filename = f"spectrum-{record_id.replace(':', '-')}.pdf"
    return spectrum_print_response(
        output, content,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-SHA256": result["sha256"],
            "X-Curve-Count": str(result["curve_count"]),
            "X-Visible-Point-Count": str(result["visible_point_count"]),
        },
    )
