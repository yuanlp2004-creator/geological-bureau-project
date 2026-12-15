"""HTTP validation, desktop process-key boundary and CORS registration."""

import secrets
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse


async def request_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {
            "field": ".".join(str(part) for part in error["loc"] if part not in {"body", "query", "path"}),
            "code": str(error["type"]),
        }
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "code": "request_validation_failed",
                "message": "输入数据无效，请检查字段格式和范围",
                "errors": errors,
            }
        },
    )


async def require_process_key(request: Request, call_next):
    # 进程密钥用于证明请求属于本次由 Tauri 启动的 sidecar；
    # Bearer 身份认证仍是彼此独立的用户级门禁。
    runtime = request.app.state.runtime
    process_key = runtime.process_key
    if process_key and request.method != "OPTIONS":
        supplied = request.headers.get("X-GeoSpectrum-Process-Key", "")
        if not secrets.compare_digest(supplied, process_key):
            return JSONResponse(
                status_code=403, content={"detail": {"code": "PROCESS_KEY_REQUIRED", "message": "本地进程密钥无效"}}
            )
    recovery = runtime.sidecar_recovery
    if recovery is None or request.method in {"GET", "HEAD", "OPTIONS"}:
        return await call_next(request)
    if not recovery.begin_request():
        return JSONResponse(status_code=409, content={
            "detail": {"code": "update_in_progress", "message": "正在退出并安装更新"}
        })
    try:
        return await call_next(request)
    finally:
        recovery.end_request()


def register_middleware(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, request_validation_error)
    app.middleware("http")(require_process_key)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "tauri://localhost",
            "http://tauri.localhost",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Authorization", "X-Correlation-ID", "X-GeoSpectrum-Process-Key"],
        expose_headers=[
            "X-Page-Count", "X-Field-Count", "X-Method-Version", "X-Content-SHA256", "Content-Disposition",
            "X-Curve-Count", "X-Visible-Point-Count",
        ],
    )
