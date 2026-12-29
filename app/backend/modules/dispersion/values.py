from __future__ import annotations
import math
import sqlite3
import threading
from contextlib import contextmanager
from functools import wraps
from dataclasses import dataclass
from enum import Enum
from typing import Any

from ...errors import DomainError
from ...serialization import stable_json as _json


class DispersionState(str, Enum):
    DRAFT = "draft"
    PRE_EXCITATION = "pre_excitation"
    BURN = "burn"
    DARK = "dark"
    PAUSED = "paused"
    STOPPING = "stopping"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"


class DispersionError(DomainError):
    pass


def _finite(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise DispersionError("dispersion_value_invalid", f"{field} must be numeric", details={"field": field}) from exc
    if not math.isfinite(result):
        raise DispersionError("dispersion_value_invalid", f"{field} must be finite", details={"field": field})
    return result


@dataclass
class _TaskContext:
    task: sqlite3.Row
    layout: sqlite3.Row
    profile: sqlite3.Row | dict


@contextmanager
def _task_scope(service, task_id):
    with service._locks_guard:
        lock = service._locks.setdefault(task_id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise DispersionError("dispersion_task_busy", "当前色散任务正在执行另一项操作，请稍后重试", status_code=409)
    try:
        yield
    finally:
        lock.release()


def _task_command(operation):
    @wraps(operation)
    def command(self, task_id, *args, **kwargs):
        with _task_scope(self, task_id):
            return operation(self, task_id, *args, **kwargs)
    return command
