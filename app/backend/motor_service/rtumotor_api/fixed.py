"""Fixed-grating adapter: explicitly performs no motor or serial operation."""
import math

from .protocol import MotorError


class FixedAngleTurnAdapter:
    def __init__(self, fixed_angle_deg: float, *, reference_note: str):
        if type(fixed_angle_deg) not in {int, float} or not math.isfinite(fixed_angle_deg) or not isinstance(reference_note, str) or not reference_note.strip():
            raise MotorError("motor_fixed_reference_invalid", "Provide a finite fixed angle and its configuration record", status_code=422)
        self.fixed_angle_deg = fixed_angle_deg
        self.reference_note = reference_note

    def turn(self, *, angle_deg: float, correlation_id: str) -> dict:
        if type(angle_deg) not in {int, float} or not math.isfinite(angle_deg) or angle_deg != self.fixed_angle_deg:
            raise MotorError("motor_fixed_angle_mismatch", "A fixed grating cannot execute a different angle", status_code=422)
        return {"event_type": "turn_complete", "angle_deg": self.fixed_angle_deg,
                "correlation_id": correlation_id, "mode": "fixed", "movement_performed": False,
                "reference_note": self.reference_note, "simulated": False, "hardware_position_measured": False}
