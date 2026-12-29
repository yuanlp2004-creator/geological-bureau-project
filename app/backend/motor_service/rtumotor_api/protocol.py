"""AgeMotion RTU protocol, traced to RtuMotor and CtrlAndCom_CHN §§4.2–4.4.

One logical register per transaction. Integers are big endian across the entire
value (including 32/64 bits); only the CRC is little endian. No automatic retry.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Protocol


class MotorError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 409, **details):
        super().__init__(message)
        self.code, self.message, self.status_code = code, message, status_code
        self.details = details

    def detail(self):
        return {"code": self.code, "message": self.message, "details": self.details}


@dataclass(frozen=True)
class Register:
    address: int
    size: int = 2
    signed: bool = False
    writable: bool = False


REGISTERS = {
    "control": Register(0x00, writable=True),
    "error_code": Register(0x02),
    "input_type": Register(0x08, writable=True),
    "current_max": Register(0x10), "current_min": Register(0x11),
    "current_set": Register(0x12, writable=True),
    "current_low": Register(0x13, writable=True),
    "current_low_wait_ms": Register(0x14, writable=True),
    "current": Register(0x15),
    "voltage_break": Register(0x1E, writable=True),
    "position": Register(0x20, 8, True, True),
    "position_set": Register(0x24, 8, True, True),
    "resolution": Register(0x28, 4),
    "pulse_length": Register(0x2A, 4, writable=True),
    "pulse_position": Register(0x2C, 4, True, True),
    "pulse_position_set": Register(0x2E, 4, True, True),
    "position_error_alarm": Register(0x30, 4, writable=True),
    "position_error_allowed": Register(0x32, 4, writable=True),
    "time_error_allowed": Register(0x34, writable=True),
    "position_error": Register(0x38, 8, True),
    "pulse_position_error": Register(0x3C, 4, True),
    "velocity_set": Register(0x40, writable=True),
    "velocity_start": Register(0x41, writable=True),
    "velocity_filter": Register(0x42, writable=True),
    "velocity_factor": Register(0x43),
    "velocity_filter_com": Register(0x44, writable=True),
    "velocity": Register(0x45, signed=True),
    "velocity_zero": Register(0x46, writable=True),
    "velocity_filter_zero": Register(0x47, writable=True),
    "bus_watchdog_ms": Register(0x60, writable=True),
    "bus_address": Register(0x61, writable=True),
    "bus_baud": Register(0x62, 4, writable=True),
    "port": Register(0x80),
    "port_hi_flag": Register(0x81, writable=True),
    "port_lo_flag": Register(0x82, writable=True),
    "port_flip_flag": Register(0x83, writable=True),
    "port_config": Register(0x84, 8, writable=True),
    "input_band": Register(0x90, 4, writable=True),
    "motor_sn0": Register(0x2000, 8, writable=True),
    "motor_sn1": Register(0x2004, 8, writable=True),
    "motor_sn2": Register(0x2008, 8, writable=True),
    "motor_sn3": Register(0x200C, 8, writable=True),
    "motor_name": Register(0x2100, 8, writable=True),
    "motor_date": Register(0x2104, 4, writable=True),
    "motor_number": Register(0x2106, 4, writable=True),
    "servo": Register(0x2108, writable=True),
    "cpu_temperature": Register(0x0300, signed=True),
    "sink_temperature": Register(0x0301, signed=True),
    "driver_name": Register(0x8000, 8),
    "driver_date": Register(0x8008, 8),
    "driver_number": Register(0x800C, 8),
}

CONTROL = {"enable": 0, "free": 4, "pause": 8, "stop": 0x1000,
           "save_restart": 1, "restart_flag": 0x80, "offset_to_zero": 0x100}


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def frame(body: bytes) -> bytes:
    return body + crc16(body).to_bytes(2, "little")


def request(address: int, name: str, value: int | None = None) -> bytes:
    if type(address) is not int or not 1 <= address <= 247:
        raise MotorError("motor_address_invalid", "RTU address must be 1..247", status_code=422)
    reg = REGISTERS[name]
    prefix = reg.address.to_bytes(2, "big")
    if value is None:
        return frame(bytes([address, 4 if reg.size == 2 else 3]) + prefix + (reg.size // 2).to_bytes(2, "big"))
    if not reg.writable or type(value) is not int:
        raise MotorError("motor_register_invalid", "Register is read-only or value is not an integer", status_code=422)
    try:
        data = value.to_bytes(reg.size, "big", signed=reg.signed)
    except OverflowError as exc:
        raise MotorError("motor_value_overflow", "Value does not fit the register", status_code=422) from exc
    if reg.size == 2:
        return frame(bytes([address, 6]) + prefix + data)
    return frame(bytes([address, 16]) + prefix + (reg.size // 2).to_bytes(2, "big") + bytes([reg.size]) + data)


class Transport(Protocol):
    def write(self, data: bytes) -> int: ...
    def read(self, size: int) -> bytes: ...
    def close(self) -> None: ...


class RtuClient:
    def __init__(self, transport: Transport, address: int = 1, timeout: float = .2, interval: float = .03):
        request(address, "error_code")
        if not .02 <= timeout <= 5 or not .002 <= interval <= 1:
            raise MotorError("motor_timing_invalid", "Invalid RTU timing", status_code=422)
        self.transport, self.address = transport, address
        self.timeout, self.interval = timeout, interval
        self.lock = threading.RLock()
        # Set before acquiring higher-level service locks so STOP can preempt a
        # multi-transaction read sequence after its current RTU exchange.
        self.stop_requested = threading.Event()
        self.poisoned = False
        self.next_tx = 0.0
        self.last_exchange: dict = {}

    def _read_exact(self, size: int, deadline: float) -> bytes:
        data = bytearray()
        while len(data) < size:
            if time.monotonic() >= deadline:
                raise MotorError("motor_response_timeout", "Incomplete RTU response", received=len(data), expected=size)
            chunk = self.transport.read(size - len(data))
            if time.monotonic() >= deadline:
                raise MotorError("motor_response_timeout", "RTU response arrived after its deadline")
            if len(chunk) > size - len(data):
                raise MotorError("motor_response_invalid", "Transport returned excess bytes")
            data.extend(chunk)
            if not chunk:
                time.sleep(.001)
        return bytes(data)

    def exchange(self, name: str, value: int | None = None) -> int | None:
        tx = request(self.address, name, value)
        with self.lock:
            is_stop = name == "control" and value is not None and bool(value & CONTROL["stop"])
            if self.stop_requested.is_set() and not is_stop:
                raise MotorError("motor_stop_pending", "STOP has priority over subsequent bus transactions")
            if self.poisoned:
                raise MotorError("motor_link_uncertain", "Reconnect after a failed transaction; command is not retried")
            time.sleep(max(0, self.next_tx - time.monotonic()))
            # STOP may arrive while this thread owns the bus during the frame
            # gap. No ordinary frame may escape after that request.
            if self.stop_requested.is_set() and not is_stop:
                raise MotorError("motor_stop_pending", "STOP arrived during the inter-frame gap")
            rx = b""
            try:
                deadline = time.monotonic() + self.timeout
                if self.transport.write(tx) != len(tx):
                    raise MotorError("motor_short_write", "Serial write was incomplete")
                rx = self._read_exact(3, deadline)
                if rx[0] != self.address or rx[1] not in {tx[1], tx[1] | 0x80}:
                    raise MotorError("motor_response_mismatch", "RTU address or function mismatch")
                if rx[1] & 0x80:
                    size = 5
                elif tx[1] in {3, 4}:
                    if rx[2] != REGISTERS[name].size:
                        raise MotorError("motor_byte_count_invalid", "Unexpected register byte count")
                    size = 5 + rx[2]
                else:
                    size = 8
                rx += self._read_exact(size - len(rx), deadline)
                if crc16(rx[:-2]) != int.from_bytes(rx[-2:], "little"):
                    raise MotorError("motor_crc_invalid", "RTU response CRC failed")
                if rx[1] & 0x80:
                    raise MotorError("motor_modbus_exception", "Driver rejected the request", exception_code=rx[2])
                if tx[1] in {6, 16}:
                    if rx[:6] != tx[:6]:
                        raise MotorError("motor_write_echo_invalid", "Write echo differs from address/value/count sent")
                    return None
                return int.from_bytes(rx[3:-2], "big", signed=REGISTERS[name].signed)
            except (OSError, MotorError) as exc:
                self.poisoned = True
                if isinstance(exc, MotorError):
                    raise
                raise MotorError("motor_transport_error", str(exc)) from exc
            finally:
                self.next_tx = time.monotonic() + self.interval
                self.last_exchange = {"tx_hex": tx.hex(" "), "rx_hex": rx.hex(" "), "register": name, "uncertain": self.poisoned}

    def read(self, name: str) -> int:
        return self.exchange(name)

    def write(self, name: str, value: int) -> None:
        self.exchange(name, value)

    def best_effort_stop(self) -> dict:
        """A poisoned RTU stream cannot confirm a response. Emit STOP once only."""
        with self.lock:
            tx = request(self.address, "control", CONTROL["stop"])
            try:
                time.sleep(max(0, self.next_tx - time.monotonic()))
                sent = self.transport.write(tx) == len(tx)
                return {"stop_sent": sent, "stop_confirmed": False, "tx_hex": tx.hex(" ")}
            except OSError as exc:
                return {"stop_sent": False, "stop_confirmed": False, "error": str(exc)}
            finally:
                self.poisoned = True
                self.next_tx = time.monotonic() + self.interval

    def request_stop(self):
        self.stop_requested.set()

    def clear_stop_request(self):
        self.stop_requested.clear()

    def send_restart(self) -> dict:
        """Reboot may suppress its reply; do not replay this flash-writing command."""
        with self.lock:
            if self.stop_requested.is_set():
                raise MotorError("motor_stop_pending", "STOP takes precedence over saving and restarting")
            if self.poisoned:
                raise MotorError("motor_link_uncertain", "Reconnect before saving driver parameters")
            tx = request(self.address, "control", CONTROL["save_restart"])
            time.sleep(max(0, self.next_tx - time.monotonic()))
            if self.stop_requested.is_set():
                raise MotorError("motor_stop_pending", "STOP arrived before the restart command")
            try:
                if self.transport.write(tx) != len(tx):
                    raise MotorError("motor_short_write", "Restart command may be incomplete; do not retry automatically")
                return {"restart_sent": True, "restart_confirmed": False}
            except OSError as exc:
                raise MotorError("motor_transport_error", str(exc)) from exc
            finally:
                self.poisoned = True
                self.next_tx = time.monotonic() + self.interval
                self.last_exchange = {"tx_hex": tx.hex(" "), "rx_hex": "", "register": "control", "uncertain": True}

    def send_only(self, name: str, value: int) -> dict:
        """Legacy OutOnly write: one send, no assumed acknowledgement or reuse."""
        tx = request(self.address, name, value)
        with self.lock:
            is_stop = name == "control" and bool(value & CONTROL["stop"])
            if self.stop_requested.is_set() and not is_stop:
                raise MotorError("motor_stop_pending", "STOP takes precedence over send-only writes")
            if self.poisoned:
                raise MotorError("motor_link_uncertain", "Reconnect before another transaction")
            time.sleep(max(0, self.next_tx - time.monotonic()))
            if self.stop_requested.is_set() and not is_stop:
                raise MotorError("motor_stop_pending", "STOP arrived before the send-only command")
            try:
                if self.transport.write(tx) != len(tx):
                    raise MotorError("motor_short_write", "Write may be incomplete; do not retry automatically")
                return {"command_sent": True, "command_confirmed": False, "requires_reconnect": True}
            except OSError as exc:
                raise MotorError("motor_transport_error", str(exc)) from exc
            finally:
                self.poisoned = True
                self.next_tx = time.monotonic() + self.interval
                self.last_exchange = {"tx_hex": tx.hex(" "), "rx_hex": "", "register": name, "uncertain": True}

    def close(self):
        with self.lock:
            self.transport.close()


def serial_client(port: str, address: int, baud: int, timeout: float) -> RtuClient:
    request(address, "error_code")  # Reject invalid direct-SDK inputs before opening a port.
    if not isinstance(port, str) or not port or baud not in {9600, 19200, 38400, 57600, 115200} or not .02 <= timeout <= 5:
        raise MotorError("motor_serial_configuration_invalid", "Invalid port, baud rate or response timeout", status_code=422)
    transport = None
    try:
        import serial
        transport = serial.Serial(port=port, baudrate=baud, bytesize=8, parity="E", stopbits=1,
                                  timeout=min(.02, timeout), write_timeout=timeout,
                                  xonxoff=False, rtscts=False, dsrdtr=False)
        transport.reset_input_buffer()
    except ImportError as exc:
        raise MotorError("motor_serial_dependency_missing", "Install backend requirements (pyserial)") from exc
    except OSError as exc:
        if transport is not None:
            transport.close()
        raise MotorError("motor_port_unavailable", str(exc)) from exc
    # 30 ms also exceeds 3.5 character times at all supported baud rates.
    return RtuClient(transport, address, timeout)


class SimulatedTransport:
    """RTU device emulator: exercises the same codec, including partial reads."""
    def __init__(self):
        self.values = {name: 0 for name in REGISTERS}
        # Generic protocol fixture. MotorService overwrites geometry from the
        # active profile; keep the legacy values for direct RtuMotor parity.
        self.values.update(resolution=76800, pulse_length=12, current_min=20,
                           current_max=100, current_set=100, current_low=50,
                           velocity_set=640, velocity_start=16, velocity_factor=20,
                           bus_watchdog_ms=65535, bus_address=1, bus_baud=19200)
        self.buffer = b""
        self.closed = False
        self.stall = False
        self.history: list[bytes] = []

    def _sync_pulses(self):
        length = self.values["pulse_length"]
        for current, pulse in (("position", "pulse_position"), ("position_set", "pulse_position_set")):
            value = self.values[current]
            self.values[pulse] = (abs(value) // length) * (-1 if value < 0 else 1)

    def _advance(self):
        if self.values["control"] & (CONTROL["pause"] | CONTROL["free"]):
            self.values["velocity"] = 0
        elif self.stall and self.values["position"] != self.values["position_set"]:
            self.values["velocity"] = 1
        else:
            self.values["position"] = self.values["position_set"]
            self.values["velocity"] = 0
        self._sync_pulses()

    def write(self, data: bytes) -> int:
        if self.closed:
            raise OSError("closed")
        self.history.append(data)
        if frame(data[:-2]) != data:
            raise OSError("bad request CRC")
        address = int.from_bytes(data[2:4], "big")
        name = next(key for key, reg in REGISTERS.items() if reg.address == address)
        reg = REGISTERS[name]
        if data[1] in {3, 4}:
            if name in {"pulse_position", "pulse_position_set"}:
                self._sync_pulses()
            value = self.values[name]
            self.buffer = frame(data[:2] + bytes([reg.size]) + value.to_bytes(reg.size, "big", signed=reg.signed))
        else:
            value = int.from_bytes(data[4:6] if data[1] == 6 else data[7:-2], "big", signed=reg.signed)
            self.values[name] = value
            if name == "pulse_position":
                self.values["position"] = value * self.values["pulse_length"]
                self._sync_pulses()
            if name in {"position", "pulse_length"}:
                self._sync_pulses()
            if name == "pulse_position_set":
                self.values["position_set"] = value * self.values["pulse_length"]
                self._advance()
            if name == "position_set":
                self._advance()
            if name == "control" and value & CONTROL["offset_to_zero"]:
                self.values["position"] -= self.values["position_set"]
                self.values["position_set"] = 0
                self.values["control"] = value & 0x8C
                self._sync_pulses()
            if name == "control" and value & CONTROL["save_restart"]:
                self.values["control"] = 0
            if name == "control" and value & CONTROL["stop"]:
                self.values["position_set"] = self.values["position"]
                self.values["pulse_position_set"] = self.values["pulse_position"]
                self.values["velocity"] = 0
                self.values["control"] = value & 0x80
            elif name == "control" and not value & (CONTROL["save_restart"] | CONTROL["offset_to_zero"]):
                self._advance()
            self.buffer = frame(data[:6])
        return len(data)

    def read(self, size: int) -> bytes:
        result, self.buffer = self.buffer[:min(size, 2)], self.buffer[min(size, 2):]
        return result

    def close(self):
        self.closed = True
