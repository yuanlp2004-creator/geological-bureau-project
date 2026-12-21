"""CCD-only Windows receive path. The serial adapter still owns the COM handle.

pySerial 3.5 calls ClearCommError inside read() and in_waiting, discarding its
flags. Its reset and buffer-size helpers also ignore the Win32 return value.
Use the same open port, timeout and overlapped event. No process-wide hooks
and no second reader on the port.
"""
from __future__ import annotations

import ctypes
import sys

import serial

from .values import DeviceError


_WORD = ctypes.c_uint16
_DWORD = ctypes.c_uint32


class _CommProperties(ctypes.Structure):
    # WinBase.h COMMPROP (fixed part, including the initial WCHAR).
    _fields_ = [
        ("wPacketLength", _WORD), ("wPacketVersion", _WORD),
        ("dwServiceMask", _DWORD), ("dwReserved1", _DWORD),
        ("dwMaxTxQueue", _DWORD), ("dwMaxRxQueue", _DWORD),
        ("dwMaxBaud", _DWORD), ("dwProvSubType", _DWORD),
        ("dwProvCapabilities", _DWORD), ("dwSettableParams", _DWORD),
        ("dwSettableBaud", _DWORD), ("wSettableData", _WORD),
        ("wSettableStopParity", _WORD), ("dwCurrentTxQueue", _DWORD),
        ("dwCurrentRxQueue", _DWORD), ("dwProvSpec1", _DWORD),
        ("dwProvSpec2", _DWORD), ("wcProvChar", _WORD),
    ]


_ERRORS = {
    0x0001: "CE_RXOVER", 0x0002: "CE_OVERRUN", 0x0004: "CE_RXPARITY",
    0x0008: "CE_FRAME", 0x0010: "CE_BREAK", 0x0100: "CE_TXFULL",
    0x0200: "CE_PTO", 0x0400: "CE_IOE", 0x0800: "CE_DNS", 0x1000: "CE_OOP", 0x8000: "CE_MODE",
}


class WindowsReceive:
    def __init__(self, port, api, get_properties):
        self._port = port
        self._api = api
        self._get_properties = get_properties
        self.high_water = 0

    @classmethod
    def for_port(cls, port) -> WindowsReceive | None:
        if sys.platform != "win32":
            return None
        from serial import win32
        from serial.serialwin32 import Serial

        if not isinstance(port, Serial):
            return None
        query = ctypes.WinDLL("kernel32", use_last_error=True).GetCommProperties
        query.argtypes = (ctypes.c_void_p, ctypes.POINTER(_CommProperties))
        query.restype = ctypes.c_int
        return cls(port, win32, query)

    def configure(self, rx_size: int, tx_size: int) -> dict:
        handle = self._port._port_handle
        accepted = bool(self._api.SetupComm(handle, rx_size, tx_size))
        setup_error = None if accepted else self._api.GetLastError()
        props = _CommProperties()
        props.wPacketLength = ctypes.sizeof(props)
        props.dwProvSpec1 = 0xE73CF52E  # COMMPROP_INITIALIZED
        reported = bool(self._get_properties(handle, ctypes.byref(props)))
        query_error = None if reported else ctypes.get_last_error()
        # Zero is not evidence of the requested capacity.
        actual = (props.dwCurrentRxQueue or None) if reported else None
        self.high_water = 0
        return {"requested_rx": rx_size, "requested_tx": tx_size,
                "setup_ok": accepted, "setup_error": setup_error, "query_error": query_error,
                "reported_rx": actual, "verified": bool(accepted and actual and actual >= rx_size)}

    def purge(self, *, output: bool = False) -> None:
        api = self._api
        flags = api.PURGE_RXCLEAR | api.PURGE_RXABORT
        if output:
            flags |= api.PURGE_TXCLEAR | api.PURGE_TXABORT
        if not api.PurgeComm(self._port._port_handle, flags):
            raise serial.SerialException(f"清空串口缓冲失败（PurgeComm {api.GetLastError()}）")

    def pending(self, stage: str) -> int:
        api = self._api
        flags, status = api.DWORD(), api.COMSTAT()
        if not api.ClearCommError(self._port._port_handle, ctypes.byref(flags), ctypes.byref(status)):
            raise serial.SerialException(f"ClearCommError failed ({api.GetLastError()})")
        queued = int(status.cbInQue)
        self.high_water = max(self.high_water, queued)
        if flags.value:
            names = [name for bit, name in _ERRORS.items() if flags.value & bit]
            label = ", ".join(names) or hex(flags.value)
            raise DeviceError("serial_rx_fault", f"串口接收错误 {label}，本次传输不可用",
                              details={"flags": flags.value, "errors": names, "stage": stage,
                                       "queued_rx": queued, "high_water_rx": self.high_water})
        return queued

    def read(self, size: int) -> bytes:
        port, api = self._port, self._api
        self.pending("before_read")
        event = port._overlapped_read
        data, count = ctypes.create_string_buffer(size), api.DWORD()
        if not api.ResetEvent(event.hEvent):
            raise serial.SerialException(f"ResetEvent failed ({api.GetLastError()})")
        started = api.ReadFile(port._port_handle, data, size, ctypes.byref(count), ctypes.byref(event))
        if not started:
            error = api.GetLastError()
            if error != api.ERROR_IO_PENDING:
                self.pending("read_failed")
                raise serial.SerialException(f"ReadFile failed ({error})")
        if not api.GetOverlappedResult(port._port_handle, ctypes.byref(event), ctypes.byref(count), True):
            error = api.GetLastError()
            self.pending("completion_failed")
            raise serial.SerialException(f"GetOverlappedResult failed ({error})")
        self.pending("after_read")
        return data.raw[:count.value]
