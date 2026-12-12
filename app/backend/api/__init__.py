"""Static API bindings for the module manifests."""
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute

from ..modules.manifest import registered_manifests, validate_manifests
from .system import about_router, router as system_router
from .deployment_access import router as deployment_access_router
from .auth import router as auth_router
from .methods import router as methods_router
from .legacy_migration import router as legacy_migration_router
from .spectrum_migration import router as spectrum_migration_router
from .result_migration import router as result_migration_router
from .spectrum_viewer import router as spectrum_viewer_router
from .sample_queues import router as sample_queues_router
from .devices import router as devices_router
from .dispersion import router as dispersion_router
from .acquisition import router as acquisition_router
from .hardware_acquisition import router as hardware_acquisition_router
from .mercury_calibration import router as mercury_calibration_router
from .maintenance import router as maintenance_router
from .postprocessing import router as postprocessing_router
from .reports import router as reports_router
from .analysis import router as analysis_router
from .events import router as events_router


_MODULE_ROUTERS: dict[str, tuple[APIRouter, ...]] = {
    'core': (system_router, events_router),
    'about-diagnostics': (about_router, deployment_access_router),
    'auth': (auth_router,),
    'methods': (methods_router,),
    'legacy-migration': (legacy_migration_router,),
    'sample-queues': (sample_queues_router,),
    'spectrum-migration': (spectrum_migration_router,),
    'result-migration': (result_migration_router,),
    'spectrum-viewer': (spectrum_viewer_router,),
    'devices': (devices_router, mercury_calibration_router),
    'dispersion': (dispersion_router,),
    'acquisition': (acquisition_router, hardware_acquisition_router),
    'analysis': (analysis_router,),
    'postprocessing': (postprocessing_router,),
    'reports': (reports_router,),
    'maintenance': (maintenance_router,),
}


def register_api(app: FastAPI) -> None:
    manifests = registered_manifests()
    validate_manifests(manifests)
    module_keys = {manifest.key for manifest in manifests}
    if module_keys != _MODULE_ROUTERS.keys():
        raise ValueError(f"API bindings differ from module manifests: {sorted(module_keys ^ _MODULE_ROUTERS.keys())}")

    registered: set[tuple[str, str]] = set()
    for manifest in manifests:
        routers = _MODULE_ROUTERS[manifest.key]
        endpoints: list[tuple[str, str]] = []
        for router in routers:
            for route in router.routes:
                if isinstance(route, APIRoute):
                    endpoints.extend((method, route.path) for method in route.methods)
                elif isinstance(route, APIWebSocketRoute):
                    endpoints.append(('WEBSOCKET', route.path))
        if manifest.diagnostic_path and ('GET', urlsplit(manifest.diagnostic_path).path) not in endpoints:
            raise ValueError(f"diagnostic GET is missing from API bindings: {manifest.key}")
        for endpoint in endpoints:
            if endpoint in registered:
                raise ValueError(f"duplicate API route: {endpoint[0]} {endpoint[1]}")
            registered.add(endpoint)

    for manifest in manifests:
        for router in _MODULE_ROUTERS[manifest.key]:
            app.include_router(router)
