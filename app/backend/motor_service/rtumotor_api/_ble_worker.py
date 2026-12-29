"""Private Windows worker for the supplied BleUartLib. No motor commands here."""
import ctypes as c
import hashlib
import json
import re
import sys
import threading
import time
from pathlib import Path

LIB = Path(__file__).resolve().parent / "native" / "CH9140DLL.dll"
DIGEST = "697193f75771143380f3c9042176c8a41eb99f2e91959699f72effaf651bc411"
_MAC = rb"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}"
_DEVICE = re.compile(rb"BluetoothLE#BluetoothLE" + _MAC + rb"-(" + _MAC + rb")", re.I)
_output = threading.Lock()


def emit(**parts):
    with _output:
        print(json.dumps(parts, ensure_ascii=True), flush=True)


class Device(c.Structure):
    _fields_ = [("name", c.c_char * 260), ("ident", c.c_char * 260),
                ("signal", c.c_int), ("chip", c.c_ubyte)]


def candidates(devices):
    found = {}
    for dev in devices:
        match = _DEVICE.fullmatch(dev.ident)
        if not match or dev.chip not in b"013":
            continue
        address = match[1].decode().replace(":", "").upper()
        name = dev.name.decode("utf-8", "replace")
        item = dict(address=address, name="".join(x for x in name if x.isprintable())[:80],
                    signal_dbm=dev.signal, chip="CH914" + chr(dev.chip))
        found[dev.ident.lower()] = (item, dev.ident)
    return sorted(found.values(), key=lambda pair: -pair[0]["signal_dbm"])


class Radio:
    def __init__(self):
        if sys.platform != "win32" or c.sizeof(c.c_void_p) != 8:
            raise RuntimeError("motor_ble_platform")
        if not LIB.is_file() or hashlib.sha256(LIB.read_bytes()).hexdigest() != DIGEST:
            raise RuntimeError("motor_ble_library")
        self.dll = c.WinDLL(str(LIB))
        self.lost = threading.Event()
        self.handle = None
        handle = c.c_void_p
        link = c.WINFUNCTYPE(None, handle, c.c_ubyte)
        modem = c.WINFUNCTYPE(None, handle, c.c_int, c.c_int, c.c_int, c.c_int)
        data = c.WINFUNCTYPE(None, handle, handle, c.c_ulong)
        # Keep callback objects alive through close, even on late notifications.
        self.callbacks = (link(self.changed), modem(lambda *_: None), data(self.receive))
        self.bind("Init", None)()
        if not self.bind("IsBluetoothOpened", c.c_int)():
            raise RuntimeError("motor_ble_off")
        self.enum = self.bind("EnumDevice", None, c.c_ulong, c.c_char_p, c.POINTER(Device), c.POINTER(c.c_ulong))
        self.start = self.bind("UartOpenDevice", handle, c.c_char_p, link, modem, data)
        self.configure = self.bind("UartSetSerialBaud", c.c_int, handle, c.c_int, c.c_int, c.c_int, c.c_int)
        self.send = self.bind("UartWriteBuffer", c.c_int, handle, c.c_char_p, c.c_int)
        self.release = self.bind("CloseDevice", None, handle)

    def bind(self, name, result, *args):
        fn = getattr(self.dll, "CH9140" + name)
        fn.restype, fn.argtypes = result, args
        return fn

    def changed(self, _, state):
        if not state and not self.lost.is_set():
            self.lost.set()
            emit(error="motor_ble_lost")

    def receive(self, _, ptr, size):
        if not size or self.lost.is_set():
            return
        if not ptr or size > 8192:
            self.changed(None, 0)
            return
        emit(data=c.string_at(ptr, size).hex())

    def scan(self):
        buf = (Device * 512)()
        count = c.c_ulong(255)
        self.enum(4200, c.create_string_buffer(100), buf, c.byref(count))
        return candidates(buf[:min(count.value, 255)])

    def open(self, devices, address, baud):
        matches = [(item, ident) for item, ident in devices if item["address"] == address]
        if len(matches) != 1:
            raise RuntimeError("motor_ble_ambiguous" if matches else "motor_ble_missing")
        item, identifier = matches[0]
        self.identifier = c.create_string_buffer(identifier, 520)
        self.handle = self.start(self.identifier, *self.callbacks)
        if not self.handle:
            raise RuntimeError("motor_ble_open")
        if self.lost.wait(.45):
            raise RuntimeError("motor_ble_lost")
        if not self.configure(self.handle, baud, 8, 1, 2):
            raise RuntimeError("motor_ble_format")
        if self.lost.wait(.55):
            raise RuntimeError("motor_ble_lost")
        return item

    def close(self):
        if self.handle:
            self.release(self.handle)
            self.handle = None


def main():
    radio = Radio()
    try:
        command = json.loads(sys.stdin.readline())
        devices = radio.scan()
        if command["op"] == "scan":
            emit(result=[item for item, _ in devices])
            return
        if command["op"] != "open":
            raise RuntimeError("motor_ble_worker")
        emit(result=radio.open(devices, command["address"], command["baud"]))
        for line in sys.stdin:
            command = json.loads(line)
            if command["op"] == "close":
                return
            if command["op"] != "write" or radio.lost.is_set():
                raise RuntimeError("motor_ble_lost")
            frame = bytes.fromhex(command["frame"])
            if not 1 <= len(frame) <= 256:
                raise RuntimeError("motor_ble_worker")
            emit(result=radio.send(radio.handle, frame, len(frame)))
    finally:
        radio.close()


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        emit(error=str(exc))
    except OSError:
        emit(error="motor_ble_library")
    except Exception:
        emit(error="motor_ble_worker")

