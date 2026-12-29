"""Acquisition API boundary; business services retain their existing behavior."""

from __future__ import annotations
from ..schemas.acquisition import QueuedSampleSelection, SampleSessionCreate, SampleListChange, SampleListResult
from ..schemas.preliminary import PreliminaryCaptureCreate
from .preliminary import create_preliminary_session
from ..modules.devices import DeviceError, prepare_motor_turn
from typing import Any, Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from ..schemas.acquisition import (AcquisitionTaskCreate, AcquisitionIntervalMark, AcquisitionRename,
                                   AcquisitionDiscard, AcquisitionIntervention, AcquisitionObservationCalibration,
                                   AcquisitionSavedPositions)
from ..schemas.acquisition_responses import AcquisitionInterventionResponse, AcquisitionTaskResponse
from ..schemas.system import PreliminaryConditions
from ..schemas.spectrum_responses import SpectrumPointFrames
from ..auth import Session
from ..modules.sample_queues import SampleQueueError
from ..modules.acquisition import AcquisitionError, CaptureObservation
from ..modules.analysis import AnalysisError
from ..modules.methods import MethodDomainError
from ..runtime import Runtime
from .dependencies import get_runtime, require_permission
from .deployment_access import require_activation
from .errors import translate_errors

router = APIRouter()


@router.post('/api/v1/acquisitions/samples/manage', tags=['acquisition'], response_model=SampleListResult)
def manage_samples(payload: SampleListChange, session: Session = Depends(require_permission('acquisition.write')),
                   *, runtime: Runtime = Depends(get_runtime)) -> dict:
    if payload.analysis_run_id and not {'analysis.read', 'analysis.execute'}.issubset(session.permissions):
        raise HTTPException(status_code=403, detail='permission denied')
    with translate_errors(AcquisitionError, AnalysisError, MethodDomainError), runtime.database.write() as db:
        db.execute('BEGIN IMMEDIATE')
        service = runtime.acquisition_service()
        service.manage_samples(db, payload.sample_ids, payload.remove_id, payload.original_sample_ids, session.user_id,
                               analysis_run_id=payload.analysis_run_id)
        run_id = None
        if payload.analysis_run_id:
            run_id = runtime.analysis_service().rebuild_sample_list(
                db, payload.analysis_run_id, payload.sample_ids, payload.remove_id, session.user_id)
        return {'run_id': run_id}


@router.post('/api/v1/acquisitions/evaporation-sessions', status_code=201, tags=['acquisition'],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def create_evaporation_session(payload: PreliminaryCaptureCreate,
                               session: Session = Depends(require_permission('acquisition.write')), *,
                               runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError, SampleQueueError):
        return create_preliminary_session('evaporation', payload, runtime, session)


@router.get('/api/v1/acquisitions/sample-context', tags=['acquisition'])
def current_sample_context(_: Session = Depends(require_permission('acquisition.read')), *,
                           runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError):
        return runtime.acquisition_service().current_sample_context()


@router.post('/api/v1/acquisitions/sample-sessions', status_code=201, tags=['acquisition'],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def create_sample_session(payload: SampleSessionCreate,
                          session: Session = Depends(require_permission('acquisition.write')), *,
                          runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError, SampleQueueError, DeviceError):
        service = runtime.acquisition_service()
        context = service.current_sample_context(preflight=False, use_queue=payload.naming_mode == 'pre_recorded')
        profile = context['profile']
        position_controlled = context['position_controlled']
        if profile['transport'] == 'serial' and 'acquisition.execute' not in session.permissions:
            raise HTTPException(status_code=403, detail='permission denied')
        try:
            service.check_session_number(payload.name, payload.confirmed_existing_task_id)
        except AcquisitionError as error:
            if error.code == 'sample_session_number_exists':
                existing = service.get_task(error.details['task_id'])
                error.details.update(runtime.work_files.replacement_details(existing, context['method']))
            raise
        previous = None
        if payload.replace_manifest_sha256:
            if payload.confirmed_existing_task_id:
                previous = service.get_task(payload.confirmed_existing_task_id)
            if not previous or runtime.work_files.replacement_details(previous, context['method']).get(
                    'replace_manifest_sha256') != payload.replace_manifest_sha256:
                raise AcquisitionError('sample_work_file_changed', '原批次已变化，请重新确认', status_code=409)
        devices = runtime.devices_service()
        with devices.capture_session('sample-acquisition', profile['id'], session.user_id,
                                     position_controlled=position_controlled):
            if position_controlled:
                prepare_motor_turn(runtime.database, devices.profile(profile['id']), context['position_angles'])
            sample = {
                'queue_id': context['queue']['id'], 'queue_item_id': context['item']['id'],
                'management_sample': context['item']['name'].upper().startswith('D'),
            } if payload.naming_mode == 'pre_recorded' else {'repeat_count': 1}
            fields = {
                **payload.model_dump(exclude={'confirmed_existing_task_id', 'replace_manifest_sha256'}),
                'task_kind': 'sample', 'name': payload.name,
                'method_id': context['method']['id'], 'method_version': context['method']['version'],
                'device_profile_id': profile['id'],
                **sample,
            }
            task = runtime.work_files.begin_sample(
                lambda db: service.create_task(fields, session.user_id, connection=db, check_session_number=True,
                                               confirmed_existing_task_id=payload.confirmed_existing_task_id),
                session.user_id, previous_task=previous, replace_hash=payload.replace_manifest_sha256)
        return runtime.messages.task(task, source='acquisition', category='acquisition')


@router.get("/api/v1/acquisitions/options", tags=["acquisition"])
def acquisition_options(
    _: Session = Depends(require_permission("acquisition.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    return {**runtime.acquisition_service().options(),
            "preliminary_defaults": runtime.service.get_settings()["preliminary"]}


@router.put("/api/v1/acquisitions/defaults", tags=["acquisition"])
def save_evaporation_defaults(payload: PreliminaryConditions,
    session: Session = Depends(require_permission("acquisition.write")), *, runtime: Runtime = Depends(get_runtime)) -> dict:
    return runtime.service.save_preliminary_conditions("evaporation", payload, session.user_id)


@router.get("/api/v1/acquisitions/tasks", tags=["acquisition"],
             response_model=list[AcquisitionTaskResponse], response_model_exclude_unset=True)
def list_acquisition_tasks(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=2147483647),
    search: str | None = Query(default=None, max_length=120),
    sample_session_id: str | None = Query(default=None, pattern='^[a-f0-9]{32}$'),
    queue_id: int | None = Query(default=None, ge=1, le=9223372036854775807),
    group_by_queue: bool = Query(default=False),
    task_kind: Literal["sample", "evaporation"] | None = Query(default=None),
    include_discarded: bool = Query(default=True),
    _: Session = Depends(require_permission("acquisition.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict[str, Any]]:
    return runtime.acquisition_service().list_tasks(
        limit, task_kind=task_kind, include_discarded=include_discarded,
        offset=offset, search=search, sample_session_id=sample_session_id,
        queue_id=queue_id, group_by_queue=group_by_queue,
    )


@router.delete("/api/v1/acquisitions/evaporation-sessions/{task_id}", status_code=204,
               response_class=Response, tags=["acquisition"])
def delete_evaporation_session(
    task_id: int, session: Session = Depends(require_permission("acquisition.write")),
    *, runtime: Runtime = Depends(get_runtime),
) -> Response:
    with translate_errors(AcquisitionError, SampleQueueError):
        runtime.acquisition_service().discard_session(task_id, session.user_id, completed_evaporation_only=True)
    return Response(status_code=204)


@router.delete("/api/v1/acquisitions/tasks/{task_id}", status_code=204, response_class=Response, tags=["acquisition"])
def delete_acquisition_task(
    task_id: int, session: Session = Depends(require_permission("acquisition.write")),
    *, runtime: Runtime = Depends(get_runtime),
) -> Response:
    with translate_errors(AcquisitionError, SampleQueueError):
        runtime.acquisition_service().discard_session(task_id, session.user_id)
    return Response(status_code=204)


@router.post("/api/v1/acquisitions/tasks", status_code=201, tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def create_acquisition_task(
    payload: AcquisitionTaskCreate,
    session: Session = Depends(require_permission("acquisition.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.messages.task(runtime.acquisition_service().create_task(payload.model_dump(), session.user_id), source='acquisition', category='acquisition')


@router.get("/api/v1/acquisitions/tasks/{task_id}", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def get_acquisition_task(
    task_id: int,
    include_points: bool = Query(default=False),
    _: Session = Depends(require_permission("acquisition.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.acquisition_service().get_task(task_id, include_points=include_points)


@router.post("/api/v1/acquisitions/tasks/{task_id}/queue-sample", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def prepare_queued_sample(
    task_id: int, payload: QueuedSampleSelection, session: Session = Depends(require_permission("acquisition.write")),
    *, runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    require_activation(runtime)
    with translate_errors(AcquisitionError, SampleQueueError):
        task = runtime.acquisition_service().prepare_queued_sample(task_id, payload.model_dump(), session.user_id)
        return runtime.messages.task(task, source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/next-unnamed", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def prepare_unnamed_sample(
    task_id: int, session: Session = Depends(require_permission("acquisition.write")),
    *, cleared_after_task_id: int | None = Query(default=None, ge=1), runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    require_activation(runtime)
    with translate_errors(AcquisitionError, SampleQueueError):
        task = runtime.acquisition_service().prepare_unnamed_sample(
            task_id, session.user_id, cleared_after_task_id=cleared_after_task_id)
        return runtime.messages.task(task, source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/retest", status_code=201, tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def retest_acquisition_task(
    task_id: int, session: Session = Depends(require_permission("acquisition.write")),
    *, runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    require_activation(runtime)
    with translate_errors(AcquisitionError, SampleQueueError):
        task = runtime.acquisition_service().retest(task_id, session.user_id)
        return runtime.messages.task(task, source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/next-band", status_code=201, tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def prepare_evaporation_band(
    task_id: int, session: Session = Depends(require_permission("acquisition.write")),
    *, runtime: Runtime = Depends(get_runtime), band_name: str = Query(default='', max_length=100),
) -> dict[str, Any]:
    from .preliminary import capture_band_name

    require_activation(runtime)
    name = capture_band_name(band_name, 'acquisition.write', session)
    with translate_errors(AcquisitionError, SampleQueueError):
        task = runtime.acquisition_service().next_band(task_id, name, session.user_id)
        return runtime.messages.task(task, source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/start", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def start_acquisition_task(
    task_id: int,
    session: Session = Depends(require_permission("acquisition.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
    turn_index: int | None = Query(default=None, ge=0),
    single_turn: bool = Query(default=False),
    continuous: bool = Query(default=False),
    band_name: str | None = Query(default=None, max_length=100),
) -> dict[str, Any]:
    from .preliminary import capture_band_name

    with translate_errors(AcquisitionError, SampleQueueError, DeviceError):
        service = runtime.acquisition_service()
        current = service.get_task(task_id)
        band_name = capture_band_name(band_name, 'acquisition.write', session)
        if band_name is not None and (current['task_kind'] != 'evaporation' or current['sample_kind'] == 'preheat'):
            raise AcquisitionError('band_name_invalid', '只可为正式蒸发采集填写谱带名称')
        require_activation(runtime, begins_new_work=lambda: current["status"] == "draft" or (
            continuous and any(item["status"] == "draft" for item in current.get("capture_turns", []))))
        task = (service.start_sequence(task_id, session.user_id, turn_index=turn_index, band_name=band_name) if continuous and not single_turn
                else service.start(task_id, session.user_id, turn_index=turn_index, single_turn=single_turn, band_name=band_name))
        return runtime.messages.task(task, source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/preheat", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def preheat_acquisition_task(
    task_id: int,
    session: Session = Depends(require_permission("acquisition.execute")),
    _: Session = Depends(require_permission("acquisition.write")),
    *, runtime: Runtime = Depends(get_runtime), turn_index: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    require_activation(runtime)
    with translate_errors(AcquisitionError, SampleQueueError, DeviceError):
        service = runtime.acquisition_service()
        task = service.preheat(task_id, session.user_id, turn_index=turn_index)
        return runtime.messages.task(task, source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/step", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def step_acquisition_task(
    task_id: int,
    single_repeat: bool = Query(default=False),
    session: Session = Depends(require_permission("acquisition.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.messages.task(runtime.acquisition_service().step(task_id, session.user_id, single_repeat=single_repeat), source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/pause", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def pause_acquisition_task(
    task_id: int,
    session: Session = Depends(require_permission("acquisition.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.messages.task(runtime.acquisition_service().pause(task_id, session.user_id), source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/resume", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def resume_acquisition_task(
    task_id: int,
    session: Session = Depends(require_permission("acquisition.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.messages.task(runtime.acquisition_service().resume(task_id, session.user_id), source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/stop", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def stop_acquisition_task(
    task_id: int,
    session: Session = Depends(require_permission("acquisition.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.messages.task(runtime.acquisition_service().stop(task_id, session.user_id), source='acquisition', category='acquisition')


@router.post("/api/v1/acquisitions/tasks/{task_id}/intervene", tags=["acquisition"],
             response_model=AcquisitionInterventionResponse, response_model_exclude_unset=True)
def intervene_acquisition_task(
    task_id: int,
    payload: AcquisitionIntervention,
    session: Session = Depends(require_permission("acquisition.execute")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError, DeviceError):
        return runtime.messages.task(
            runtime.acquisition_service().intervene(task_id, payload.action, payload.reason, session.user_id),
            source="acquisition",
            category="acquisition",
        )


@router.get("/api/v1/acquisitions/tasks/{task_id}/frames", tags=["acquisition"])
def acquisition_frames(
    task_id: int,
    repeat_index: int | None = Query(default=None, ge=0, le=10),
    phase: str | None = Query(default=None),
    ccd_index: int | None = Query(default=None, ge=0, le=255),
    turn_index: int | None = Query(default=None, ge=0),
    include_points: bool = Query(default=False),
    evidence: bool = Query(default=False),
    _: Session = Depends(require_permission("acquisition.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict[str, Any]]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.acquisition_service().frames(
            task_id, repeat_index=repeat_index, phase=phase, ccd_index=ccd_index, include_points=include_points,
            turn_index=turn_index, evidence=evidence,
        )


@router.get('/api/v1/acquisitions/tasks/{task_id}/measurement-frame', tags=['acquisition'])
def acquisition_measurement_frame(
    task_id: int,
    repeat_index: int = Query(ge=0, le=10),
    turn_index: int = Query(ge=0),
    frame_index: int = Query(ge=0),
    ccd: int = Query(ge=0, le=255),
    session: Session = Depends(require_permission('acquisition.read')),
    *, runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, AnalysisError, MethodDomainError):
        return runtime.analysis_service().observe_acquisition_frame(
            runtime.acquisition_service(), task_id, repeat_index, turn_index, frame_index, ccd,
            can_analyze='analysis.read' in session.permissions,
        )


@router.get('/api/v1/acquisitions/tasks/{task_id}/observation-lines', tags=['acquisition'])
def acquisition_observation_lines(task_id: int, turn_index: int = Query(ge=0),
    repeat_index: int | None = Query(default=None, ge=0, le=10),
    _: Session = Depends(require_permission('acquisition.read')),
    _method: Session = Depends(require_permission('methods.read')),
    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError, MethodDomainError), runtime.database.read() as db:
        db.execute('BEGIN')
        observation = CaptureObservation(runtime.acquisition_service(), db, task_id, turn_index)
        lines = observation.method_lines()
        if repeat_index is not None:
            lines.update(observation.saved_calibration(repeat_index))
        return lines


@router.put('/api/v1/acquisitions/tasks/{task_id}/saved-positions', tags=['acquisition'])
def save_acquisition_positions(task_id: int, payload: AcquisitionSavedPositions,
    session: Session = Depends(require_permission('acquisition.write')),
    _: Session = Depends(require_permission('acquisition.read')),
    _method: Session = Depends(require_permission('methods.read')),
    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError, MethodDomainError), runtime.database.write() as db:
        db.execute('BEGIN IMMEDIATE')
        observation = CaptureObservation(runtime.acquisition_service(), db, task_id, payload.turn_index)
        return {'positions': observation.save_positions(payload.repeat_index, payload.positions,
            payload.previous_positions, session.user_id)}


@router.get('/api/v1/acquisitions/tasks/{task_id}/observation-band', tags=['acquisition'])
def acquisition_observation_band(task_id: int, turn_index: int = Query(ge=0), repeat_index: int = Query(ge=0, le=10),
    ccd_index: int = Query(ge=0, le=255), start: int = Query(ge=1, le=255), end: int = Query(ge=1, le=255),
    _: Session = Depends(require_permission('acquisition.read')),
    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError), runtime.database.read() as db:
        db.execute('BEGIN')
        data = CaptureObservation(runtime.acquisition_service(), db, task_id, turn_index).exposed_band(repeat_index, ccd_index, (start, end))
        return {'points': data['points']}


@router.get('/api/v1/acquisitions/tasks/{task_id}/observation-point-frames', tags=['acquisition'],
             response_model=SpectrumPointFrames, response_model_exclude_unset=True)
def acquisition_observation_point_frames(task_id: int, turn_index: int = Query(ge=0),
    repeat_index: int = Query(ge=0, le=10), ccd_index: int = Query(ge=0, le=255),
    _: Session = Depends(require_permission('acquisition.read')),
    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError), runtime.database.read() as db:
        db.execute('BEGIN')
        return CaptureObservation(runtime.acquisition_service(), db, task_id, turn_index).point_frames(repeat_index, ccd_index)


@router.post('/api/v1/acquisitions/tasks/{task_id}/observation-calibration', tags=['acquisition'])
def acquisition_observation_calibration(task_id: int, payload: AcquisitionObservationCalibration,
    _: Session = Depends(require_permission('acquisition.read')),
    _method: Session = Depends(require_permission('methods.read')),
    *, runtime: Runtime = Depends(get_runtime)) -> dict:
    with translate_errors(AcquisitionError, MethodDomainError), runtime.database.read() as db:
        db.execute('BEGIN')
        observation = CaptureObservation(runtime.acquisition_service(), db, task_id, payload.turn_index)
        return {'positions': observation.correct(payload.repeat_index, payload.scope, payload.interval,
            payload.frame_index, payload.prior_positions, payload.ccd_index, payload.frame_sha256)}


@router.post("/api/v1/acquisitions/tasks/{task_id}/intervals", tags=["acquisition"])
def mark_acquisition_interval(
    task_id: int,
    payload: AcquisitionIntervalMark,
    session: Session = Depends(require_permission("acquisition.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.acquisition_service().mark_interval(task_id, payload.model_dump(), session.user_id)


@router.get("/api/v1/acquisitions/tasks/{task_id}/analysis", tags=["acquisition"])
def acquisition_analysis(
    task_id: int,
    repeat_index: int | None = Query(default=None, ge=0, le=10),
    _: Session = Depends(require_permission("acquisition.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.acquisition_service().analysis(task_id, repeat_index)


@router.get("/api/v1/acquisitions/samples/{sample_id}/bands", tags=["acquisition"])
def acquisition_sample_bands(
    sample_id: int,
    ccd_index: int | None = Query(default=None, ge=0, le=255),
    include_points: bool = Query(default=False),
    _: Session = Depends(require_permission("acquisition.read")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> list[dict[str, Any]]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.acquisition_service().band(sample_id, ccd_index, include_points)


@router.post("/api/v1/acquisitions/tasks/{task_id}/samples/{sample_id}/rename", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def rename_acquisition_sample(
    task_id: int,
    sample_id: int,
    payload: AcquisitionRename,
    session: Session = Depends(require_permission("acquisition.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        if payload.name_length is None:
            return runtime.acquisition_service().rename(task_id, sample_id, payload.post_name, session.user_id)
        return runtime.acquisition_service().rename(task_id, sample_id, payload.post_name, session.user_id,
                                                    name_length=payload.name_length)


@router.post("/api/v1/acquisitions/tasks/{task_id}/discard", tags=["acquisition"],
             response_model=AcquisitionTaskResponse, response_model_exclude_unset=True)
def discard_acquisition_sample(
    task_id: int, payload: AcquisitionDiscard,
    session: Session = Depends(require_permission("acquisition.write")),
    *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        return runtime.acquisition_service().discard(task_id, payload.reason, session.user_id)


@router.get("/api/v1/acquisitions/tasks/{task_id}/measurements", tags=["acquisition"])
def acquisition_measurements(
    task_id: int, _: Session = Depends(require_permission("acquisition.read")),
    *, runtime: Runtime = Depends(get_runtime)
) -> dict[str, Any]:
    with translate_errors(AcquisitionError, SampleQueueError):
        # 采集服务提供公开读快照，分析服务复用正式公式计算即时值；此读取不建立正式分析运行。
        snapshot = runtime.acquisition_service().measurement_snapshot(task_id)
        return runtime.analysis_service().measurement_results(snapshot)
