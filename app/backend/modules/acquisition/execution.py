"""Decide acquisition transitions from persisted progress and capture events."""

from enum import Enum, auto
from typing import Literal, NamedTuple

from .values import AcquisitionError, AcquisitionState


class StepAction(Enum):
    TICK_COUNTDOWN = auto()
    WAIT_FOR_REPEAT = auto()
    START_REPEAT = auto()
    FINISH_PRE_EXCITATION = auto()
    READ_INITIAL_SIMULATION = auto()
    READ_SIMULATION = auto()
    READ_SERIAL = auto()


def plan_step(
    status: str, *, serial: bool, single_repeat: bool, pre_excitation_seconds: float,
) -> StepAction:
    if status == "between_repeats":
        return StepAction.WAIT_FOR_REPEAT if single_repeat or serial else StepAction.START_REPEAT
    if status == "countdown":
        return StepAction.READ_SERIAL if serial else StepAction.TICK_COUNTDOWN
    if status in {"pre_excitation", "burn", "dark"}:
        if serial:
            return StepAction.READ_SERIAL
        if status == "pre_excitation":
            return StepAction.FINISH_PRE_EXCITATION if pre_excitation_seconds > 0 else StepAction.READ_INITIAL_SIMULATION
        return StepAction.READ_SIMULATION
    raise AcquisitionError(
        "acquisition_task_not_running", "当前任务未处于可采集状态", details={"status": status}, status_code=409
    )


def countdown_tick(remaining: float, period: float) -> tuple[AcquisitionState, float]:
    remaining = max(0.0, remaining - period)
    state = AcquisitionState.COUNTDOWN if remaining else AcquisitionState.PRE_EXCITATION
    return state, remaining


def serial_countdown_finished(status: str, capture_phase: str) -> bool:
    return status == "countdown" and capture_phase not in {"countdown", "turning"}


class FrameProgress(NamedTuple):
    burn_captured: int
    dark_captured: int
    next_phase: Literal["burn", "dark"] | None


def frame_received(
    phase: Literal["burn", "dark"], *, burn_captured: int, dark_captured: int, burn_count: int, dark_count: int,
) -> FrameProgress:
    if phase == "burn":
        burn_captured += 1
        if burn_captured < burn_count:
            return FrameProgress(burn_captured, dark_captured, "burn")
        return FrameProgress(burn_captured, dark_captured, "dark" if dark_count > 0 else None)
    dark_captured += 1
    return FrameProgress(burn_captured, dark_captured, "dark" if dark_captured < dark_count else None)


def capture_completed(
    *, more_turns: bool, single_turn: bool, completed_repeats: int, repeat_count: int,
) -> AcquisitionState:
    if more_turns:
        return AcquisitionState.PAUSED if single_turn else AcquisitionState.BURN
    return AcquisitionState.BETWEEN_REPEATS if completed_repeats < repeat_count else AcquisitionState.COMPLETED


class AttemptAction(str, Enum):
    ACCEPT = "accept"
    WARN = "warn"
    RETRY = "retry"
    MANUAL = "manual"
    STOP = "stop"
    FAIL = "fail"


def resolve_attempt(
    *, complete: bool, damaged: bool, has_anomalies: bool, policy: str, limit: int, retries: int, can_restart: bool,
) -> AttemptAction:
    if complete and not has_anomalies:
        return AttemptAction.ACCEPT
    if complete and policy == "warn" and limit == 0:
        return AttemptAction.WARN
    if can_restart and retries < limit:
        return AttemptAction.RETRY
    if can_restart and policy == "manual":
        return AttemptAction.MANUAL
    if damaged and policy == "warn" and limit == 0:
        return AttemptAction.FAIL
    return AttemptAction.STOP
