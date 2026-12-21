"""Replay timed CCD bursts at the COM boundary without opening a real port."""
from __future__ import annotations

import ctypes
import hashlib
from functools import partial
from importlib.resources import files
from types import SimpleNamespace

import pytest

from backend.modules.devices import serial_acq, serial_windows
from backend.modules.devices.profiles import validate_profile
from backend.modules.devices.serial_acq import SerialAcqAdapter
from backend.modules.devices.values import ACQ_BYTES, ACQ_FRAME_BYTES, DeviceError
from backend.modules.devices.serial_windows import WindowsReceive
from backend.config import AppConfig
from backend.runtime import Runtime


OLD = tuple(files("backend.resources.simulator").joinpath(name).read_bytes()
            for name in ("280-288.acq", "291-299.acq", "303-310.acq"))
END = b"\x00"


class TimedWire:
    """Schedule driver deliveries, including those that arrive between reads."""
    def __init__(self):
        self.now = 0.
        self.blocks = []
        self.queued = bytearray()
        self.writes = []
        self.max_chunk = 113
        self.replies = []

    def monotonic(self):
        return self.now

    def perf_counter_ns(self):
        return round(self.now * 1e9)

    def sleep(self, seconds):
        self.now += seconds

    def wait(self, deadline):
        self.now = max(self.now, deadline)
        return True

    def at(self, when, block):
        self.blocks.append((when, block))
        self.blocks.sort(key=lambda item: item[0])

    @property
    def in_waiting(self):
        while self.blocks and self.blocks[0][0] <= self.now + 1e-9:
            self.queued.extend(self.blocks.pop(0)[1])
        return len(self.queued)

    def read(self, size):
        if not self.in_waiting:
            self.now = min(self.now + .05, self.blocks[0][0] if self.blocks else float("inf"))
        n = min(self.in_waiting, self.max_chunk, size)
        block = bytes(self.queued[:n])
        del self.queued[:n]
        return block

    def write(self, data):
        self.writes.append(data)
        if data == END and self.replies:
            for delay, chunk in self.replies.pop(0):
                self.at(self.now + delay, chunk)
        return len(data)

    def reset_input_buffer(self):
        if self.in_waiting:
            self.queued.clear()

    def reset_output_buffer(self):
        pass

    def close(self):
        pass


@pytest.fixture
def replay(monkeypatch):
    def make(count=4, period=2, baud=460800):
        wire = TimedWire()
        notices = []
        monkeypatch.setattr(serial_acq, "time", wire)
        monkeypatch.setattr(serial_acq.serial, "Serial", lambda **kw: wire)
        adapter = SerialAcqAdapter(on_notice=lambda kind, _, severity, details: notices.append((kind, details)))
        adapter.connect(validate_profile(dict(name="replay", transport="serial", baud_rate=baud)),
                        correlation_id="offline")
        # Schedule relative to the time of the F0 command.
        wire.now = 0.
        monkeypatch.setattr(adapter, "_wait_until", wire.wait)
        adapter.prepare_capture(pre_seconds=0, burn_seconds=period, burn_count=count, dark_seconds=0,
                                dark_count=0, correlation_id="offline", sample_capture=True)
        return wire, adapter, notices
    return make


@pytest.mark.parametrize("missing", [42, 47, 1329])
@pytest.mark.parametrize("period,late", [(1, .96), (2, 1.96)])
def test_previous_tail_is_quarantined_before_next_record(replay, missing, period, late):
    wire, adapter, notices = replay(period=period)
    edge = 2 + 2 * period
    wire.at(edge-period+.70, OLD[0])
    wire.at(edge+.70, OLD[1][:-missing])
    wire.at(edge+late, OLD[1][-missing:])
    wire.at(edge+period+.70, OLD[2])
    wire.at(edge+2*period+.70, OLD[0])
    adapter._run()
    events = list(adapter._frames.queue)
    assert [(e.event_type, e.frame_index) for e in events] == [
        ("frame", 0), ("frame_gap", 1), ("frame", 2), ("frame", 3)]
    assert events[1].details["actual"] == ACQ_BYTES-missing
    assert events[2].details["sha256"] == hashlib.sha256(OLD[2]).hexdigest()
    assert events[3].details["sha256"] == hashlib.sha256(OLD[0]).hexdigest()
    assert dict(notices)["frame_tail_quarantined"]["sha256"] == hashlib.sha256(OLD[1][-missing:]).hexdigest()
    assert wire.writes == [bytes([0xf0, 0, int(period*4), 5, 0xf0]), END]
    assert adapter.diagnostics()["stop_confirmed"] and not wire.in_waiting


@pytest.mark.parametrize("missing", [42, 47, 1329])
def test_late_tail_cannot_make_short_terminal_reply_complete(replay, missing):
    wire, adapter, notices = replay()
    wire.at(4.70, OLD[0])
    wire.at(6.70, OLD[1][:-missing])
    wire.at(7.96, OLD[1][-missing:])
    wire.at(8.70, OLD[2])
    wire.at(9.70, OLD[0][:-missing])
    wire.at(11.4, OLD[1])  # Unsolicited full transfer after the failed last slot.
    adapter._run()
    assert not adapter.diagnostics()["stop_confirmed"]
    assert adapter._stop_error.code == "serial_stop_unconfirmed"
    assert adapter._error.details["actual"] == ACQ_BYTES-missing
    assert dict(notices)["stop_unconfirmed"]["response_error"]["code"] == "serial_stop_boundary"
    assert "stop_confirmed" not in dict(notices)
    assert [e.details["sha256"] for e in list(adapter._frames.queue) if e.event_type == "frame"] == [
        hashlib.sha256(d).hexdigest() for d in (OLD[0], OLD[2])]
    assert wire.writes == [bytes.fromhex("f0000805f0"), END]
    # A subsequent explicit retry purges stale input and requires its own clean response.
    wire.now = 12.
    wire.replies.append([(.4, OLD[2])])
    adapter.confirm_stop(correlation_id="retry")
    assert adapter.diagnostics()["stop_confirmed"] and adapter._stop_error is None
    assert wire.writes == [bytes.fromhex("f0000805f0"), END, END]
    assert adapter.diagnostics()["trace"][-1]["sha256"] == hashlib.sha256(OLD[2]).hexdigest()


@pytest.mark.parametrize("mode", ["split_zeros", "joined", "excess", "late_excess", "second_header", "third_header"])
def test_abort_cannot_acknowledge_mixed_or_extra_bytes(replay, mode):
    wire, adapter, notices = replay()
    bad = bytearray(OLD[0])
    bad[ACQ_FRAME_BYTES] = 1
    wire.at(4.70, bad)
    if mode == "split_zeros":
        # Even a stream that parses as a zero spectrum must not bridge an idle interval.
        reply = [(.02, bytes(42)), (.26, bytes(ACQ_BYTES-42))]
    elif mode == "joined":
        reply = [(.3, OLD[0][-42:] + OLD[2][:-42])]
    elif mode in ("second_header", "third_header"):
        corrupt = bytearray(OLD[2])
        corrupt[ACQ_FRAME_BYTES * (1 if mode == "second_header" else 2)] = 1
        reply = [(.3, corrupt)]
    else:
        reply = [(.3, OLD[2]), (.3 if mode == "excess" else .32, b"\x00")]
    wire.replies.append(reply)
    adapter._run()
    assert adapter._error.code == "acq_frame_header_invalid"
    assert adapter._stop_error.code == "serial_stop_unconfirmed"
    assert not adapter.diagnostics()["stop_confirmed"]
    assert "stop_confirmed" not in dict(notices) and not adapter.pending_frames
    assert wire.writes == [bytes.fromhex("f0000805f0"), END]


def test_stop_is_single_use_purges_old_data_and_keeps_legacy_first_status(replay):
    wire, adapter, _ = replay()
    wire.queued.extend(bytes(42))
    response = b"\xf9" + OLD[2][1:]
    wire.replies.append([(.1, response[:42]), (.12, response[42:])])
    with pytest.raises(DeviceError, match="独立确认"):
        adapter._read_stop_response()
    adapter._issue_stop()
    adapter._read_stop_response()
    assert adapter.diagnostics()["trace"][-1]["sha256"] == hashlib.sha256(response).hexdigest()
    assert adapter.diagnostics()["stop_confirmed"]
    with pytest.raises(DeviceError, match="独立确认"):
        adapter._read_stop_response()
    assert wire.writes == [END]


def test_late_clock_wakeup_cannot_borrow_the_next_burst(replay):
    wire, adapter, _ = replay()
    wire.wait(4.)
    wire.at(4.7, OLD[0][:-42])
    wire.at(5.8, OLD[0][-42:])
    receive = wire.read

    def delayed(size):
        block = receive(size)
        if block and size == 42:
            wire.now = 6.01
        return block

    wire.read = delayed
    with pytest.raises(DeviceError) as caught:
        adapter._capture_frame("burn", 0, 0., next_cycle=6.)
    assert caught.value.code == "serial_frame_boundary"
    assert not adapter.pending_frames


@pytest.mark.parametrize("mode", ["immediate", "contiguous_zeros", "unknown_prefix"])
def test_ambiguous_after_gap_cannot_become_a_spectrum(replay, mode):
    wire, adapter, notices = replay()
    wire.at(4.7, OLD[0][:-42])
    if mode == "unknown_prefix":
        wire.at(5.95, bytes(41))
    else:
        wire.at(6.7, bytes(42) if mode == "contiguous_zeros" else OLD[0][-42:])
    wire.at(6.7, bytes(ACQ_BYTES) if mode == "contiguous_zeros" else OLD[1])
    wire.replies.append([(.6, OLD[2])])
    adapter._run()
    assert not any(x.event_type == "frame" for x in list(adapter._frames.queue))
    assert adapter._error.code == "serial_frame_boundary"
    assert "frame_gap" in dict(notices)
    assert adapter.diagnostics()["stop_confirmed"] and wire.writes[-1] == END


class _Comstat(ctypes.Structure):
    _fields_ = [("cbInQue", ctypes.c_uint32)]


class _Overlapped(ctypes.Structure):
    _fields_ = [("hEvent", ctypes.c_void_p)]


class SimulatedWin32:
    """No system handles: only the Win32 calls used by WindowsReceive."""
    DWORD, COMSTAT, ERROR_IO_PENDING = ctypes.c_uint32, _Comstat, 997
    PURGE_TXABORT, PURGE_RXABORT, PURGE_TXCLEAR, PURGE_RXCLEAR = 1, 2, 4, 8

    def __init__(self, wire, flags=()):
        self.wire = wire
        self.flags = iter(flags)
        self.accept, self.report, self.capacity = True, True, 65536
        self.setup = []
        self.purges = []
        self.reject_purges = set()

    def PurgeComm(self, handle, flags):
        self.purges.append(flags)
        if len(self.purges) in self.reject_purges:
            return False
        if flags & self.PURGE_RXCLEAR:
            self.wire.reset_input_buffer()
        if flags & self.PURGE_TXCLEAR:
            self.wire.reset_output_buffer()
        return True

    def SetupComm(self, handle, rx, tx):
        self.setup.append((rx, tx))
        return self.accept

    def GetCommProperties(self, handle, props):
        assert props._obj.wPacketLength == 64 and props._obj.dwProvSpec1 == 0xE73CF52E
        assert type(props._obj).dwCurrentRxQueue.offset == 48
        props._obj.dwCurrentRxQueue = self.capacity
        return self.report

    def GetLastError(self):
        return 997 if self.accept else 87

    def ClearCommError(self, handle, flags, status):
        flags._obj.value = next(self.flags, 0)
        status._obj.cbInQue = self.wire.in_waiting
        return True

    def ResetEvent(self, event):
        return True

    def ReadFile(self, handle, target, size, count, overlapped):
        data = self.wire.read(size)
        ctypes.memmove(target, data, len(data))
        count._obj.value = len(data)
        return False

    def GetOverlappedResult(self, handle, event, count, wait):
        return wait

    def reader(self):
        port = SimpleNamespace(_port_handle=None, _overlapped_read=_Overlapped())
        return WindowsReceive(port, self, self.GetCommProperties)


@pytest.mark.parametrize("baud", [460800, 921600])
@pytest.mark.parametrize("period", [1, 2])
@pytest.mark.parametrize("chunk_size", [42, 8193, 24579])
def test_timed_8n2_stream_preserves_every_sample(replay, baud, period, chunk_size):
    wire, adapter, _ = replay(count=3, period=period, baud=baud)
    driver = SimulatedWin32(wire)
    adapter._windows_rx = driver.reader()
    wire.max_chunk = chunk_size
    for index, data in enumerate(OLD):
        start = 2 + period * (index + 1) + .118
        # A driver delivers packets independently of the host's read length.
        for offset in range(0, len(data), 1024):
            part = data[offset:offset + 1024]
            wire.at(start + (offset + len(part)) * 11 / baud, part)
    adapter._run()
    assert adapter.diagnostics()["stop_confirmed"] and not adapter.capture_error
    assert wire.writes == [bytes([0xf0, 0, period * 4, 4, 0xf0]), END]
    assert [e.details["sha256"] for e in list(adapter._frames.queue)] == [
        hashlib.sha256(raw).hexdigest() for raw in OLD]
    assert not wire.in_waiting and not wire.blocks
    assert driver.purges == [15, 10]


@pytest.mark.parametrize("failed", [1, 2, 3])
def test_win32_purge_failure_never_starts_or_confirms_from_an_unclean_buffer(replay, failed):
    wire, adapter, _ = replay()
    driver = SimulatedWin32(wire)
    driver.reject_purges.add(failed)
    adapter._windows_rx = driver.reader()
    # A failed pre-excitation purge needs END. A failed END purge must not
    # trust even a full, well-formed response until a separate stop retry.
    wire.at(4.7, b"\x01" + OLD[0][1:])
    wire.replies.append([(.2, OLD[1])])
    adapter._run()
    assert not adapter.pending_frames
    if failed == 1:
        assert driver.purges == [15] and not wire.writes
        assert "PurgeComm" in adapter._error.message and not adapter.diagnostics()["stop_confirmed"]
        return
    assert driver.purges == [15, 10, 10]
    assert wire.writes == [bytes.fromhex("f0000805f0"), END]
    if failed == 2:
        assert "PurgeComm" in adapter._error.message
        assert adapter.diagnostics()["stop_confirmed"]
        return
    assert not adapter.diagnostics()["stop_confirmed"] and adapter._stop_error.code == "serial_stop_unconfirmed"
    assert "PurgeComm" in adapter._stop_error.details["reason"]
    wire.wait(wire.now + .3)
    assert wire.in_waiting == ACQ_BYTES
    wire.replies.append([(.25, OLD[2])])
    adapter.confirm_stop(correlation_id="fresh")
    assert adapter.diagnostics()["stop_confirmed"] and adapter._stop_error is None
    assert driver.purges[-1] == 15 and wire.writes[-2:] == [END, END]
    assert adapter.diagnostics()["trace"][-1]["sha256"] == hashlib.sha256(OLD[2]).hexdigest()


@pytest.mark.parametrize("stage", ["explicit", "scheduled", "transition"])
def test_extra_bytes_arriving_just_after_a_full_driver_read_are_rejected(replay, stage):
    wire, adapter, _ = replay(count=1)
    adapter._windows_rx = SimulatedWin32(wire).reader()
    if stage == "explicit":
        wire.replies.append([(.1, OLD[1]), (.12, bytes(42))])
        adapter._issue_stop()
        with pytest.raises(DeviceError) as error:
            adapter._read_stop_response()
        fault = error.value
    elif stage == "scheduled":
        wire.at(4.7, OLD[0])
        wire.at(4.72, bytes(42))
        adapter._run()
        fault = adapter._error
        assert adapter._stop_error.code == "serial_stop_unconfirmed"
    else:
        adapter.prepare_capture(pre_seconds=0, burn_seconds=2, burn_count=1, dark_seconds=1,
                                dark_count=1, correlation_id="transition", sample_capture=True)
        wire.at(4.7, OLD[0][:-42])
        wire.at(5.1, OLD[1])
        wire.at(5.12, bytes(42))
        adapter._run()
        fault = adapter._error
        assert [e.event_type for e in list(adapter._frames.queue)] == ["frame_gap"]
    assert fault.code == "serial_frame_boundary" and fault.details["queued_rx"] == 42
    assert not adapter.diagnostics()["stop_confirmed"] and wire.writes.count(END) == 1
    assert not any(e.event_type == "frame" for e in list(adapter._frames.queue))


@pytest.mark.parametrize("failure", ["read_failed", "completion_failed"])
def test_driver_failure_retains_line_error_flags(replay, failure):
    wire, adapter, _ = replay()
    driver = SimulatedWin32(wire, [0, 10])
    adapter._windows_rx = driver.reader()
    if failure == "read_failed":
        driver.GetLastError = lambda: 31
    else:
        driver.GetOverlappedResult = lambda *args: False
    with pytest.raises(DeviceError) as error:
        adapter._read_transfer()
    assert error.value.code == "serial_rx_fault"
    assert error.value.details["stage"] == failure
    assert error.value.details["errors"] == ["CE_OVERRUN", "CE_FRAME"]
    assert error.value.details["received"] == 0
    assert not adapter.pending_frames and not adapter.diagnostics()["stop_confirmed"]


@pytest.mark.parametrize("accepted,reported,size,verified", [
    (True, True, 65536, True), (True, True, 4096, False), (True, True, 0, False),
    (True, False, 65536, False), (False, True, 65536, False),
])
def test_driver_capacity_requires_success_and_readback(replay, monkeypatch, accepted, reported, size, verified):
    wire, adapter, notices = replay()
    driver = SimulatedWin32(wire)
    driver.accept, driver.report, driver.capacity = accepted, reported, size
    monkeypatch.setattr(serial_windows.ctypes, "get_last_error", lambda: 50, raising=False)
    adapter._windows_rx = driver.reader()
    adapter._prepare_receiver()
    details = adapter.diagnostics()["receive_buffer"]
    assert details["verified"] is verified
    assert details["reported_rx"] == (size if reported and size else None)
    assert details["setup_error"] == (None if accepted else 87)
    assert details["query_error"] == (None if reported else 50)
    assert dict(notices)["serial_buffer"]["verified"] is verified
    assert driver.setup == [(65536, 4096)]


@pytest.mark.parametrize("flags,stage,expected", [
    ([1], "before_read", ["CE_RXOVER"]), ([0, 2], "after_read", ["CE_OVERRUN"]),
    ([0, 12], "after_read", ["CE_RXPARITY", "CE_FRAME"]), ([0, 16], "after_read", ["CE_BREAK"]),
])
def test_driver_errors_are_recorded_and_cannot_publish_data(replay, flags, stage, expected):
    wire, adapter, notices = replay()
    driver = SimulatedWin32(wire, flags)
    adapter._windows_rx = driver.reader()
    wire.replies.append([(.4, OLD[2])])
    adapter._run()
    fault = dict(notices)["communication_fault"]
    assert fault["code"] == "serial_rx_fault"
    assert fault["error_details"]["stage"] == stage
    assert fault["error_details"]["errors"] == expected
    assert fault["error_details"]["flags"] == flags[-1]
    assert not adapter.pending_frames and adapter.diagnostics()["stop_confirmed"]
    assert wire.writes == [bytes.fromhex("f0000805f0"), END]


def test_driver_error_on_last_byte_prevents_stop_confirmation(replay):
    wire, adapter, _ = replay()
    driver = SimulatedWin32(wire, [0, 0, 1])
    adapter._windows_rx = driver.reader()
    wire.max_chunk = ACQ_BYTES
    wire.replies.append([(.01, OLD[2])])
    adapter._issue_stop()
    with pytest.raises(DeviceError) as fault:
        adapter._read_stop_response()
    assert fault.value.code == "serial_rx_fault" and fault.value.details["stage"] == "after_read"
    assert not adapter.diagnostics()["stop_confirmed"]


def test_driver_diagnostics_persist_even_without_a_saved_frame(replay, tmp_path):
    wire, adapter, _ = replay()
    driver = SimulatedWin32(wire, [0, 3])
    driver.capacity = 4096
    adapter._windows_rx = driver.reader()
    runtime = Runtime(AppConfig(data_dir=tmp_path))
    runtime.database.initialize()
    adapter._on_notice = partial(runtime.messages.serial_notice, source="acquisition", task_id=5)
    wire.replies.append([(.7, OLD[2])])
    try:
        adapter._run()
    finally:
        runtime.messages.close()
    events = {r["details"]["event_type"]: r for r in runtime.service.list_events(category="acquisition")}
    assert events["serial_buffer"]["severity"] == "warning"
    assert events["serial_buffer"]["details"]["reported_rx"] == 4096
    assert events["serial_buffer"]["details"]["verified"] is False
    fault = events["communication_fault"]["details"]
    assert fault["task_id"] == 5 and fault["code"] == "serial_rx_fault"
    assert fault["error_details"]["errors"] == ["CE_RXOVER", "CE_OVERRUN"]
    assert "ccd_transfer" not in events and "stop_confirmed" in events


def test_failed_purge_still_attempts_end_but_never_confirms(replay):
    wire, adapter, _ = replay()

    def cannot_clear():
        raise OSError("simulated purge failure")

    wire.reset_input_buffer = cannot_clear
    with pytest.raises(OSError, match="purge failure"):
        adapter._issue_stop()
    assert wire.writes == [END] and not adapter.diagnostics()["stop_confirmed"]
    with pytest.raises(DeviceError, match="独立确认"):
        adapter._read_stop_response()
