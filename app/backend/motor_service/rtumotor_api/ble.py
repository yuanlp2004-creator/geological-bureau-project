"""Direct CH914x transport. A fresh isolated worker owns one radio session."""
import json
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading

from .protocol import MotorError, RtuClient

_ERRORS = {
    "motor_ble_platform": "蓝牙直连需要 Windows 64 位 Python 和系统蓝牙适配器",
    "motor_ble_library": "项目内的厂商蓝牙库缺失、校验失败或无法加载",
    "motor_ble_off": "系统蓝牙未打开或适配器不可用",
    "motor_ble_missing": "未重新发现所选设备，请检查供电、距离以及其他程序是否占用",
    "motor_ble_ambiguous": "多个无线接口发现相同地址，无法唯一识别设备",
    "motor_ble_open": "已发现模块，但无线连接未建立，请排查其他连接和模块状态",
    "motor_ble_format": "模块未接受串口通信格式，未发送电机指令",
    "motor_ble_lost": "蓝牙直连已断开，设备状态未知，请检查后重新连接",
    "motor_ble_timeout": "蓝牙操作超时，连接已终止，不自动重试",
    "motor_ble_worker": "蓝牙组件意外退出或响应无效",
}


def _failure(code):
    return MotorError(code, _ERRORS.get(code, _ERRORS["motor_ble_worker"]))


def _valid_device(item):
    return (isinstance(item, dict) and isinstance(item.get("address"), str)
            and re.fullmatch("[A-F0-9]{12}", item["address"]) is not None
            and item["address"] not in ("000000000000", "FFFFFFFFFFFF"))


class BleTransport:
    """One outstanding command under RtuClient.lock. Notifications may precede ACK."""
    def __init__(self):
        if sys.platform != "win32":
            raise _failure("motor_ble_platform")
        self._invalid = threading.Event()
        self._answers = queue.Queue(maxsize=2)
        self._rx = queue.Queue(maxsize=64)
        self._buffer = bytearray()
        self._closed = False
        self._timeout = 1.
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-I", "-B", "-u", str(Path(__file__).with_name("_ble_worker.py"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, bufsize=0)
        except OSError as exc:
            raise _failure("motor_ble_worker") from exc
        self._reader = threading.Thread(target=self._listen, daemon=True, name="motor-ble-notifications")
        self._reader.start()

    @property
    def connected(self):
        return not self._invalid.is_set() and self._process.poll() is None

    def _listen(self):
        reason = "motor_ble_worker"
        try:
            for raw in self._process.stdout:
                msg = json.loads(raw)
                if not isinstance(msg, dict) or len(msg) != 1:
                    break
                if "error" in msg:
                    if isinstance(msg["error"], str) and msg["error"] in _ERRORS:
                        reason = msg["error"]
                    break
                if "data" in msg:
                    chunk = bytes.fromhex(msg["data"])
                    if not 0 < len(chunk) <= 8192:
                        break
                    self._rx.put_nowait(chunk)
                elif "result" in msg:
                    self._answers.put_nowait(msg)
                else:
                    break
        except (ValueError, OSError, TypeError, queue.Full):
            pass
        finally:
            self._invalid.set()
            try:
                self._answers.put_nowait({"error": reason})
            except queue.Full:
                pass

    def _call(self, op, timeout, **payload):
        try:
            line = (json.dumps(dict(op=op, **payload)) + "\n").encode("ascii")
            if self._process.stdin.write(line) != len(line):
                raise OSError("incomplete worker request")
            result = self._answers.get(timeout=timeout)
        except queue.Empty as exc:
            self._invalid.set()
            self._process.kill()
            raise _failure("motor_ble_timeout") from exc
        except (ValueError, OSError) as exc:
            raise _failure("motor_ble_worker") from exc
        if "error" in result:
            raise _failure(result["error"])
        if "result" not in result:
            raise _failure("motor_ble_worker")
        return result["result"]

    def write(self, data):
        if not self.connected:
            raise OSError(_ERRORS["motor_ble_lost"])
        if self._buffer or not self._rx.empty():
            raise OSError("蓝牙通道有未匹配的应答，请核对现场并重新连接")
        try:
            count = self._call("write", self._timeout, frame=data.hex())
            if type(count) is not int:
                raise _failure("motor_ble_worker")
            return count
        except MotorError as exc:
            self._invalid.set()
            raise OSError(exc.message) from exc

    def read(self, size):
        if not self._buffer:
            try:
                self._buffer.extend(self._rx.get(timeout=.01))
            except queue.Empty:
                pass
        if not self.connected:
            raise OSError(_ERRORS["motor_ble_lost"])
        chunk = bytes(self._buffer[:size])
        del self._buffer[:size]
        return chunk

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._invalid.set()
        proc = self._process
        # EOF tells the worker to release its handle. Native code may hang.
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        self._reader.join(timeout=.5)
        proc.stdout.close()


def scan_devices():
    wire = BleTransport()
    try:
        devices = wire._call("scan", 12)
        if not isinstance(devices, list) or not all(
            _valid_device(item) and isinstance(item.get("name"), str)
            and item.get("chip") in ("CH9140", "CH9141", "CH9143")
            and type(item.get("signal_dbm")) is int for item in devices
        ):
            raise _failure("motor_ble_worker")
        return {"devices": devices}
    finally:
        wire.close()


def open_client(profile):
    wire = BleTransport()
    try:
        item = wire._call("open", 40, address=profile.bluetooth_address, baud=profile.baud_rate)
        if not _valid_device(item):
            raise _failure("motor_ble_worker")
        if not wire.connected or item["address"] != profile.bluetooth_address:
            raise _failure("motor_ble_lost")
        wire._timeout = profile.response_timeout_s
        client = RtuClient(wire, profile.address, wire._timeout)
        return client, {**item, "verified_by": "wch_ble_direct", "radio_connection_verified": True}
    except BaseException:
        wire.close()
        raise

