"""GeoSpectrum 应用入口：装配运行容器、生命周期、中间件与 API。

接口位于 api/，业务服务位于 modules/，请求模型位于 schemas/。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from dataclasses import replace

from fastapi import FastAPI

from . import __version__
from .config import AppConfig
from .data_location import location, startup_directory
from .schemas.system import RuntimeEventCreate

from .runtime import Runtime
from .api import register_api
from .api.middleware import register_middleware


async def refresh_recovery_state(recovery):
    while True:
        await asyncio.sleep(0.4)
        try:
            await asyncio.to_thread(recovery.refresh)
        except Exception:
            logging.getLogger(__name__).warning("Could not confirm sidecar idle state", exc_info=True)
            await asyncio.sleep(2)


@asynccontextmanager
async def lifespan(application: FastAPI):
    runtime = application.state.runtime
    # Standalone API mode has no desktop bootstrap. Resolve only on actual startup.
    if application.state.manage_location:
        base = runtime.config.startup_dir or runtime.config.data_dir
        selected = startup_directory(base)
        if selected != runtime.config.data_dir.resolve():
            runtime = Runtime(replace(runtime.config, data_dir=selected, startup_dir=base))
            application.state.runtime = runtime
    # Preserve initialization before permission synchronization and startup audit.
    runtime.config.ensure_directories()
    runtime.database.initialize()
    runtime.auth_service.synchronize_builtin_permissions()
    runtime.start_sidecar_recovery()
    recovery = runtime.sidecar_recovery
    monitor = asyncio.create_task(refresh_recovery_state(recovery)) if recovery is not None else None
    runtime.service.append_event(RuntimeEventCreate(category="system", severity="success", message="本地服务已启动"))
    if warning := location(runtime.database).get("error"):
        runtime.service.append_event(RuntimeEventCreate(category="system", severity="warning", message=warning))
    try:
        yield
    finally:
        if monitor is not None:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor
        runtime.shutdown()
        runtime.service.append_event(RuntimeEventCreate(category="system", severity="info", message="本地服务已停止"))


def create_app(config: AppConfig | None = None, *, runtime: Runtime | None = None) -> FastAPI:
    """Build an isolated application without opening/initializing its database."""
    if config is not None and runtime is not None:
        raise ValueError("provide either config or runtime")
    application = FastAPI(title="GeoSpectrum API", version=__version__, lifespan=lifespan)
    application.state.manage_location = runtime is None
    application.state.runtime = runtime if runtime is not None else Runtime(config or AppConfig())
    register_middleware(application)
    register_api(application)
    return application


app = create_app()
