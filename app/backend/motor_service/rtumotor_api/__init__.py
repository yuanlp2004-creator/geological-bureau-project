"""Standalone AgeMotion motor API; no automatic project integration."""
from .schemas import MotorProfile, MotorParameters
from .service import MotorService, MotorTurnAdapter
from .protocol import MotorError
from .legacy import RtuMotor, TRtuAgeMotion
from .fixed import FixedAngleTurnAdapter
