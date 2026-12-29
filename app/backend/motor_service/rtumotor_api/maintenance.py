"""Conservative rolling 24-hour restart budget; reserve before uncertain writes."""
import json
import math
import os
from pathlib import Path
import threading
import time
from contextlib import contextmanager

from .protocol import MotorError


class RestartLimiter:
    _lock = threading.RLock()

    def __init__(self, path=None, clock=time.time):
        self.path = Path(path) if path is not None else None
        self.clock = clock
        self._times = []

    @contextmanager
    def _process_lock(self):
        if self.path is None:
            yield
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.with_suffix(".lock").open("a+b") as handle:
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise MotorError("motor_restart_history_busy", "另一进程正在更新重启记录，未发送重启指令") from exc
                try:
                    yield
                finally:
                    handle.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle, fcntl.LOCK_UN)
        except OSError as exc:
            raise MotorError("motor_restart_history_unavailable", "无法锁定重启记录，未发送重启指令") from exc

    def reserve(self):
        with self._lock, self._process_lock():
            try:
                times = (json.loads(self.path.read_text(encoding="utf-8"))
                         if self.path is not None and self.path.exists() else self._times)
                if not isinstance(times, list) or any(type(t) not in (float, int) or not math.isfinite(t) for t in times):
                    raise ValueError("Invalid restart history")
                now = self.clock()
                if any(t > now for t in times):
                    raise MotorError("motor_restart_clock_invalid", "系统时间早于重启记录，禁止保存重启")
                times = sorted(t for t in times if now - t < 86400)
                if times and now - times[-1] < 20:
                    raise MotorError("motor_restart_cooldown", "保存重启至少间隔20秒", retry_after_s=20-(now-times[-1]))
                if len(times) >= 10:
                    raise MotorError("motor_restart_limit", "最近24小时保存重启已达10次，禁止再次执行")
                times.append(now)
                if self.path is not None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = self.path.with_suffix(".pending")
                    with temporary.open("w", encoding="utf-8") as stream:
                        json.dump(times, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, self.path)
                self._times = times
            except (OSError, ValueError) as exc:
                if isinstance(exc, MotorError):
                    raise
                raise MotorError("motor_restart_history_unavailable", "无法可靠保存重启记录，未发送重启指令") from exc
