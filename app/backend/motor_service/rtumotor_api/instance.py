"""One motor service per Windows session, even with different HTTP ports."""
from contextlib import contextmanager
import os


@contextmanager
def service_instance():
    if os.name != 'nt':
        # Test/development fallback; deployment targets Windows.
        import fcntl
        import tempfile
        from pathlib import Path
        with (Path(tempfile.gettempdir()) / 'geospectrum-motor-service.lock').open('a+b') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, 'Local\\GeoSpectrum.RtuMotor.SingleService')
    error = ctypes.get_last_error()
    if not handle:
        raise OSError(error, 'Cannot acquire motor service instance')
    try:
        if error == 183:
            raise OSError('已有电机服务实例，不能启动第二个服务；请使用统一启动入口')
        yield
    finally:
        kernel.CloseHandle(handle)
