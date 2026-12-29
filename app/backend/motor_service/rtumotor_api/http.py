"""Optional FastAPI router. The host supplies its existing permission dependencies."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .protocol import MotorError
from .schemas import MotorCoordinate, MotorJog, MotorMove, MotorParameters, MotorProfile
from .schemas import MotorNativeMove, MotorNativeCoordinate, MotorReferenceNote, MotorPulseLength, MotorHomeConfirmation
from .ports import list_ports


class CaptureRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=160)


def create_router(service, *, read_permission, execute_permission, configure_permission, ownership=None):
    # No default allow-all dependency and no automatic integration with main.py.
    router = APIRouter(prefix="/api/v1/motors", tags=["motors"])

    def call(action, request=None, kind='read'):
        try:
            if ownership is not None and request is not None:
                if getattr(request.state, 'motor_role', None) == 'acquisition':
                    if kind == 'configure':
                        raise HTTPException(403, 'Acquisition credential cannot configure the motor')
                    if kind == 'motion' and not request.headers.get('X-Motor-Lease'):
                        raise MotorError('motor_capture_owner_required', '请先取得整段摄谱控制权')
                return ownership.run(kind, request.headers.get('X-Motor-Lease'), action,
                                     expected_session=request.headers.get('X-Motor-Session'))
            return action()
        except MotorError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail()) from exc

    def lease_token(request):
        if getattr(request.state, 'motor_role', None) != 'acquisition':
            raise HTTPException(403, 'GeoSpectrum acquisition credential required')
        return request.headers.get('X-Motor-Lease')

    @router.post('/capture/acquire', dependencies=[Depends(execute_permission)])
    def acquire(payload: CaptureRequest, request: Request):
        lease_token(request)
        return call(lambda: ownership.acquire(payload.owner))

    @router.post('/capture/heartbeat', dependencies=[Depends(execute_permission)])
    def heartbeat(request: Request):
        token = lease_token(request)
        return call(lambda: ownership.heartbeat(token))

    @router.post('/capture/release', dependencies=[Depends(execute_permission)])
    def release(request: Request):
        token = lease_token(request)
        return call(lambda: ownership.release(token))

    @router.post('/capture/acknowledge', dependencies=[Depends(configure_permission)])
    def acknowledge():
        return call(lambda: ownership.release(None, acknowledge=True))

    @router.get("/options", dependencies=[Depends(read_permission)])
    def options():
        return {"protocol": "AgeMotion Modbus RTU", "serial_format": "8E1",
                "default_transport": "simulator", "hardware_validated": False,
                "serial_links": ["ble_direct", "bluetooth"], "bluetooth_backend": "WCH BleUartLib / Windows virtual COM",
                "homing_supported": False, "automatic_homing_supported": False,
                "operator_home_confirmation_supported": True,
                "home_release_unit": "pulse", "reverse_policies": ["via_zero"],
                "position_source": "open_loop_driver_estimate", "status_expiry_supported": True,
                "restart_min_interval_s": 20, "restart_max_attempts_per_24h": 10,
                "pause_resume_supported": True,
                "pause_time_counts_toward_move_timeout": True,
                "waypoint_timing_supported": True, "timing_is_hardware_synchronized": False,
                "native_coordinates_supported": ["pulse", "mms"],
                "coordinate_assignment_supported": True, "save_restart_supported": True,
                "status_is_cached": True, "position_json_type": "decimal_string"}

    @router.get("/ports", dependencies=[Depends(read_permission)])
    def ports():
        return call(list_ports)

    @router.post("/bluetooth/scan", dependencies=[Depends(configure_permission)])
    def scan_bluetooth(request: Request):
        return call(service.scan_bluetooth, request, 'configure')

    @router.post("/debug/bluetooth-manager", dependencies=[Depends(configure_permission)])
    def bluetooth_manager(request: Request):
        from .debug_ui import launch_bluetooth_manager
        return call(launch_bluetooth_manager, request, 'configure')

    @router.get("/operations/{operation_id}", dependencies=[Depends(read_permission)])
    def operation(operation_id: str):
        return call(lambda: service.get_operation(operation_id))

    @router.get("/parameters", dependencies=[Depends(execute_permission)])
    def parameters_read(request: Request):
        return call(service.read_parameters, request)

    @router.get("/status", dependencies=[Depends(read_permission)])
    def status():
        return ownership.decorate(service.status()) if ownership else service.status()

    @router.post("/connect", dependencies=[Depends(configure_permission)])
    def connect(payload: MotorProfile, request: Request):
        return call(lambda: service.connect(payload), request, 'configure')

    @router.post("/disconnect", dependencies=[Depends(configure_permission)])
    def disconnect(request: Request):
        return call(service.disconnect, request, 'configure')

    @router.post("/refresh", dependencies=[Depends(execute_permission)])
    def refresh(request: Request):
        return call(service.refresh, request)

    @router.post("/move", status_code=202, dependencies=[Depends(execute_permission)])
    def move(payload: MotorMove, request: Request):
        return call(lambda: service.move(payload.angle_deg, payload.correlation_id), request, 'motion')

    @router.post("/jog", status_code=202, dependencies=[Depends(execute_permission)])
    def jog(payload: MotorJog, request: Request):
        return call(lambda: service.move(payload.delta_deg, payload.correlation_id, relative=True), request, 'motion')

    @router.post("/stop", dependencies=[Depends(execute_permission)])
    def stop(request: Request):
        if ownership is not None and getattr(request.state, 'motor_role', None) == 'acquisition':
            return call(lambda: ownership.stop(secret=lease_token(request), require_owner=True))
        return call(ownership.stop if ownership else service.stop)

    @router.post("/control/{action}", dependencies=[Depends(execute_permission)])
    def control(action: Literal["enable", "free", "pause", "resume", "restart_flag"], request: Request):
        return call(lambda: service.control(action), request, 'configure')

    @router.patch("/parameters", dependencies=[Depends(configure_permission)])
    def parameters(payload: MotorParameters, request: Request):
        return call(lambda: service.parameters(payload), request, 'configure')

    @router.post("/coordinate", dependencies=[Depends(configure_permission)])
    def coordinate(payload: MotorCoordinate, request: Request):
        return call(lambda: service.set_coordinate(payload.angle_deg, payload.reference_note), request, 'configure')

    @router.post("/save-restart", dependencies=[Depends(configure_permission)])
    def save_restart(request: Request):
        return call(service.save_restart, request, 'configure')

    @router.get("/diagnostics", dependencies=[Depends(read_permission)])
    def diagnostics():
        return service.diagnostics()

    @router.get("/registers/{name}", dependencies=[Depends(execute_permission)])
    def read_register(name: str, request: Request):
        return call(lambda: service.read_register(name), request)

    @router.post("/move-native", status_code=202, dependencies=[Depends(execute_permission)])
    def move_native(payload: MotorNativeMove, request: Request):
        return call(lambda: service.move_native(int(payload.value), payload.unit, payload.correlation_id), request, 'motion')

    @router.post("/coordinate-native", dependencies=[Depends(configure_permission)])
    def coordinate_native(payload: MotorNativeCoordinate, request: Request):
        return call(lambda: service.set_coordinate_native(int(payload.value), payload.unit, payload.reference_note), request, 'configure')

    @router.post("/coordinate/offset-to-zero", dependencies=[Depends(configure_permission)])
    def offset_to_zero(payload: MotorReferenceNote, request: Request):
        return call(lambda: service.offset_to_zero(payload.reference_note), request, 'configure')

    @router.post("/home/confirm-released", dependencies=[Depends(configure_permission)])
    def confirm_home_released(payload: MotorHomeConfirmation, request: Request):
        return call(lambda: service.confirm_home_released(payload.release_pulses, payload.reference_note), request, 'configure')

    @router.patch("/pulse-length", dependencies=[Depends(configure_permission)])
    def pulse_length(payload: MotorPulseLength, request: Request):
        return call(lambda: service.set_pulse_length(payload.pulse_length, payload.reference_note), request, 'configure')

    @router.post("/pause", dependencies=[Depends(execute_permission)])
    def pause(request: Request):
        return call(service.pause, request, 'motion')

    @router.post("/resume", dependencies=[Depends(execute_permission)])
    def resume(request: Request):
        return call(service.resume, request, 'motion')

    return router
