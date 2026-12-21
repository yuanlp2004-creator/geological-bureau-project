"""Sample Queues API boundary; business services retain their existing behavior."""

from __future__ import annotations

import base64
import binascii
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from ..db import utc_now
from ..schemas.sample_queues import (
    ImportedSampleQueueResponse,
    SampleQueueResponse,
    SampleQueueCreate,
    SampleQueueUpdate,
    SampleQueueRename,
    SampleQueueImport,
    SampleQueueSelection,
)
from ..auth import Session
from ..modules.sample_queues import SampleQueueError
from ..modules.sample_workbook import MIME_TYPE as WORKBOOK_MIME_TYPE
from ..runtime import Runtime
from .dependencies import get_runtime, require_permission
from .errors import translate_errors

router = APIRouter()


@router.get("/api/v1/sample-queues", tags=["sample-queues"],
             response_model=list[SampleQueueResponse], response_model_exclude_unset=True)
def list_sample_queues(
    _: Session = Depends(require_permission("samples.read")), *, runtime: Runtime = Depends(get_runtime)
) -> list[dict]:
    return runtime.sample_queue_service().list()


@router.get('/api/v1/sample-queues/current', tags=['sample-queues'],
             response_model=SampleQueueResponse | None, response_model_exclude_unset=True)
def current_sample_queue(_: Session = Depends(require_permission('samples.read')), *,
                         runtime: Runtime = Depends(get_runtime)) -> dict | None:
    return runtime.sample_queue_service().current_queue()


@router.put('/api/v1/sample-queues/current', tags=['sample-queues'],
             response_model=SampleQueueResponse | None, response_model_exclude_unset=True)
def select_sample_queue(payload: SampleQueueSelection,
                        session: Session = Depends(require_permission('samples.write')), *,
                        runtime: Runtime = Depends(get_runtime)) -> dict | None:
    with translate_errors(SampleQueueError):
        return runtime.sample_queue_service().select_queue(payload.queue_id, session.user_id)


@router.get("/api/v1/sample-queues/{queue_id}", tags=["sample-queues"],
             response_model=SampleQueueResponse, response_model_exclude_unset=True)
def get_sample_queue(
    queue_id: int, _: Session = Depends(require_permission("samples.read")), *, runtime: Runtime = Depends(get_runtime)
) -> dict:
    with translate_errors(SampleQueueError):
        return runtime.sample_queue_service().get(queue_id)


@router.post("/api/v1/sample-queues", status_code=201, tags=["sample-queues"],
             response_model=SampleQueueResponse, response_model_exclude_unset=True)
def create_sample_queue(
    payload: SampleQueueCreate,
    session: Session = Depends(require_permission("samples.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SampleQueueError):
        return runtime.sample_queue_service().create(
            payload.name, [item.model_dump() for item in payload.items], session.user_id,
            name_length=payload.name_length
        )


@router.patch("/api/v1/sample-queues/{queue_id}", tags=["sample-queues"],
             response_model=SampleQueueResponse, response_model_exclude_unset=True)
def update_sample_queue(
    queue_id: int,
    payload: SampleQueueUpdate,
    session: Session = Depends(require_permission("samples.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SampleQueueError):
        return runtime.sample_queue_service().update(
            queue_id, [item.model_dump() for item in payload.items], session.user_id,
            name_length=payload.name_length
        )


@router.post("/api/v1/sample-queues/{queue_id}/items/{item_id}/rename", tags=["sample-queues"],
             response_model=SampleQueueResponse, response_model_exclude_unset=True)
def rename_sample_queue_item(
    queue_id: int,
    item_id: int,
    payload: SampleQueueRename,
    session: Session = Depends(require_permission("samples.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SampleQueueError):
        return runtime.sample_queue_service().rename(queue_id, item_id, payload.post_name, session.user_id)


@router.delete("/api/v1/sample-queues/{queue_id}/items/{item_id}", tags=["sample-queues"],
             response_model=SampleQueueResponse, response_model_exclude_unset=True)
def delete_sample_queue_item(
    queue_id: int,
    item_id: int,
    session: Session = Depends(require_permission("samples.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SampleQueueError):
        return runtime.sample_queue_service().delete_item(queue_id, item_id, session.user_id)


@router.post("/api/v1/sample-queues/{queue_id}/clear", tags=["sample-queues"],
             response_model=SampleQueueResponse, response_model_exclude_unset=True)
def clear_sample_queue(
    queue_id: int,
    session: Session = Depends(require_permission("samples.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SampleQueueError):
        return runtime.sample_queue_service().clear(queue_id, session.user_id)


@router.post("/api/v1/sample-queues/import", status_code=201, tags=["sample-queues"],
             response_model=ImportedSampleQueueResponse, response_model_exclude_unset=True)
def import_sample_queue(
    payload: SampleQueueImport,
    session: Session = Depends(require_permission("samples.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    with translate_errors(SampleQueueError):
        # 文本和 Base64 原始字节必须且只能提供一种，Base64 严格解码后统一交给 SAM 读取器。
        if (payload.content is None) == (payload.content_base64 is None):
            raise SampleQueueError("sam_payload_invalid", "必须提供文本或原始文件字节其中一种")
        try:
            raw = (
                base64.b64decode(payload.content_base64, validate=True)
                if payload.content_base64 is not None
                else payload.content.encode("utf-8")
            )
        except (ValueError, binascii.Error) as exc:
            raise SampleQueueError("sam_payload_invalid", "文件字节编码无效") from exc
        service = runtime.sample_queue_service()
        if Path(payload.filename).suffix.lower() == '.xlsx':
            if payload.content_base64 is None:
                raise SampleQueueError('sample_workbook_invalid', 'Excel 导入需要原始工作簿文件')
            return service.import_workbook(
                raw, session.user_id, payload.queue_name or Path(payload.filename).stem,
                payload.filename, payload.last_modified_ms, replace_revision=payload.replace_revision,
            )
        return service.import_bytes(
            raw,
            session.user_id,
            payload.queue_name or Path(payload.filename).stem,
            payload.filename,
            source_mtime_ms=payload.last_modified_ms,
            encoding=payload.encoding if payload.content_base64 is not None else 'utf-8-sig',
            replace_revision=payload.replace_revision,
        )


@router.get("/api/v1/sample-queues/{queue_id}/export", tags=["sample-queues"])
def export_sample_queue(
    queue_id: int,
    format: Literal['sam', 'xlsx'] = 'sam',
    session: Session = Depends(require_permission("samples.write")),
    *,
    runtime: Runtime = Depends(get_runtime),
) -> Response:
    with translate_errors(SampleQueueError):
        service = runtime.sample_queue_service()
        content, digest = service.export_workbook(queue_id) if format == 'xlsx' else service.export_sam(queue_id)
    with runtime.database.write() as db:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                "details_json, created_at) VALUES (?, ?, 'sample_queue', "
                "?, ?, ?)"
            ),
            (
                session.user_id,
                f'sample_queue.{format}_export',
                queue_id,
                json.dumps({"sha256": digest, "bytes": len(content)}, ensure_ascii=False),
                utc_now(),
            ),
        )
    return Response(
        content=content,
        media_type=WORKBOOK_MIME_TYPE if format == 'xlsx' else "text/plain",
        headers={"Content-Disposition": f'attachment; filename="queue-{queue_id}.{format}"', "X-Source-SHA256": digest},
    )
