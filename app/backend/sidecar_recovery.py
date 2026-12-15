"""Durable restart permission for the backend instance owned by the desktop."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
from threading import Lock
from typing import Callable


MARKER_NAME = "desktop-sidecar-state.json"
LEASE_NAME = "desktop-sidecar.lease"


@contextmanager
def desktop_lease(data_dir: Path):
    """Hold a worker handle even if the freezer's parent process terminates."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / LEASE_NAME).open("a+b", buffering=0) as lease:
        if os.name == "nt":
            from msvcrt import LK_NBLCK, locking
            lease.seek(0)
            locking(lease.fileno(), LK_NBLCK, 1)
        yield


def _process_birth() -> int | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    started, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
    if not kernel.GetProcessTimes(kernel.GetCurrentProcess(), *(ctypes.byref(value) for value in (
        started, exited, kernel_time, user_time,
    ))):
        raise ctypes.WinError(ctypes.get_last_error())
    return (started.dwHighDateTime << 32) | started.dwLowDateTime


class SidecarRecovery:
    def __init__(self, data_dir: Path, generation: str, *, reconcile: bool):
        self.marker = data_dir / MARKER_NAME
        self.generation = generation
        self.reconcile = reconcile
        self._lock = Lock()
        self._state = ""
        self._in_flight = 0
        self._updating = False
        self._shutdown_confirmed = False
        self._idle_check: Callable[[], bool] | None = None
        starting = json.loads(self.marker.read_text(encoding="utf-8"))
        starting.pop("pending_stop", None)  # Accept a startup marker from an older desktop executable.
        if starting != {"generation": generation, "state": "starting"}:
            raise RuntimeError("desktop sidecar lifecycle ownership has changed")
        self._birth = _process_birth()
        self._write("starting")

    def _write(self, state: str) -> None:
        if state == self._state:
            return
        temp = self.marker.with_suffix(f".{self.generation}.tmp")
        with temp.open("w", encoding="utf-8") as stream:
            json.dump({"generation": self.generation, "state": state, "worker_pid": os.getpid(),
                       "worker_birth": self._birth}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, self.marker)
        self._state = state

    def ready(self, idle_check: Callable[[], bool]) -> None:
        with self._lock:
            self._idle_check = idle_check
            self._write("idle" if idle_check() else "busy")

    def begin_request(self) -> bool:
        with self._lock:
            if self._updating:
                return False
            # Commit the unsafe state before authorizing any request with side effects.
            self._write("busy")
            self._in_flight += 1
            return True

    def reserve_update(self) -> bool:
        with self._lock:
            # The authenticated prepare-update request itself owns one slot.
            if self._updating or self._in_flight != 1 or not self._idle_check or not self._idle_check():
                return False
            self._updating = True
            return True

    def cancel_update(self) -> None:
        with self._lock:
            self._updating = False

    def end_request(self) -> None:
        with self._lock:
            self._in_flight -= 1

    def refresh(self) -> None:
        with self._lock:
            if self._state == "busy" and not self._in_flight and self._idle_check and self._idle_check():
                self._write("idle")

    def confirm_shutdown(self) -> None:
        with self._lock:
            self._shutdown_confirmed = True

    def finish_shutdown(self) -> None:
        with self._lock:
            if self._shutdown_confirmed:
                self._write("closed")
