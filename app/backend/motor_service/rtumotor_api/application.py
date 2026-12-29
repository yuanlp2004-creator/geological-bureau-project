"""Runnable local API composition, separate from the original project's app."""
import asyncio
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .http import create_router
from .journal import EventJournal
from .schemas import MotorProfile
from .service import MotorService
from .debug_ui import create_debug_router
from .maintenance import RestartLimiter
from .ownership import CaptureOwnership

SERVICE_VERSION = '1.6.3'

def create_app(*, api_key: str, runtime_dir: Path, profile: MotorProfile | None = None,
               service: MotorService | None = None, allowed_origins: tuple[str, ...] = (),
               acquisition_key: str | None = None, ownership_timeout_s: float = 6.0):
    if len(api_key) < 32 or not api_key.isascii() or any(c.isspace() for c in api_key):
        raise ValueError("API key must contain at least 32 non-whitespace ASCII characters")
    if acquisition_key is not None and (len(acquisition_key) < 32 or not acquisition_key.isascii()
                                       or any(c.isspace() for c in acquisition_key) or acquisition_key == api_key):
        raise ValueError('Acquisition key must be a distinct token of at least 32 ASCII characters')
    runtime_dir = Path(runtime_dir)
    motor = service if service is not None else MotorService(event_sink=EventJournal(runtime_dir / "events.jsonl"),
                                                            restart_limiter=RestartLimiter(runtime_dir / "restart-history.json"))
    bearer = HTTPBearer(auto_error=False)
    ownership = CaptureOwnership(motor, timeout_s=ownership_timeout_s)
    motor.motion_permitted = ownership.motion_permitted

    def authorize(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        supplied = credentials.credentials if credentials else ""
        if secrets.compare_digest(supplied.encode('utf-8'), api_key.encode('ascii')):
            request.state.motor_role = 'debug'
        elif acquisition_key is not None and secrets.compare_digest(supplied.encode('utf-8'), acquisition_key.encode('ascii')):
            request.state.motor_role = 'acquisition'
        else:
            raise HTTPException(401, "Valid local motor API token required", headers={"WWW-Authenticate": "Bearer"})

    def configure(request: Request, _=Depends(authorize)):
        if request.state.motor_role != 'debug':
            raise HTTPException(403, 'Debug/configuration credential required')

    @asynccontextmanager
    async def lifespan(app):
        try:
            if profile is not None:
                await asyncio.to_thread(motor.connect, profile)
            ownership.start()
            app.state.ready = True
            yield
        finally:
            app.state.ready = False
            await asyncio.to_thread(ownership.close)
            await asyncio.to_thread(motor.shutdown)

    app = FastAPI(title="RtuMotor 电机控制 API", version=SERVICE_VERSION, lifespan=lifespan,
                  description="单轴电机 API。默认不连接硬件；需要 Bearer token。MMS 位置以字符串返回。")
    app.state.motor = motor
    app.state.ownership = ownership
    app.state.ready = False
    # A standalone single-user key grants admin access. The embedded router uses
    # the formal project's three existing permission dependencies instead.
    app.include_router(create_router(motor, read_permission=authorize,
                                    execute_permission=authorize, configure_permission=configure, ownership=ownership))
    app.include_router(create_debug_router())

    @app.get("/health", tags=["service"])
    def health():
        return {"service": "rtumotor-api", "version": SERVICE_VERSION, "ready": app.state.ready,
                "capture_control_version": 1}

    if allowed_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(allowed_origins),
                          allow_methods=["GET", "POST", "PATCH"],
                          allow_headers=["Authorization", "Content-Type", "X-Motor-Lease", "X-Motor-Session"])
    return app
