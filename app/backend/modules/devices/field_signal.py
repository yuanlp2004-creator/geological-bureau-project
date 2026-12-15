"""Deterministic, field-derived CCD signals for the simulator only."""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
from importlib.resources import files
import io
import json
import math
import random
import struct
from zipfile import BadZipFile, ZipFile

from .replay import CATALOG_SHA, Replay
from .values import ACQ_POINTS_PER_CCD, DeviceError, DeviceEvent

MODEL = "field-ccd-v2"
CHANNELS = 6
LINE = struct.Struct(f"<{ACQ_POINTS_PER_CCD}H")
# Observed clipped ADC level in the selected files. No effect on serial data.
SATURATION = 53247


@dataclass(frozen=True)
class MethodSignal:
    """An opt-in, versioned simulation scene in calibrated detector coordinates."""

    model = "method-peaks-v1"
    method_sha256: str
    # Logical CCD, centre in pixels, emission rate in counts per second.
    peaks: tuple[tuple[int, float, float], ...]


@lru_cache(maxsize=1)
def _profiles():
    try:
        root = files("backend.resources")
        manifest = json.loads(root.joinpath("resource-manifest.json").read_bytes())
        item = next(r for r in manifest["resources"] if r["key"] == "simulator.field-signals")
        payload = root.joinpath("simulator").joinpath("field-signals.zip").read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if digest.upper() != item["sha256"] or len(payload) != item["bytes"]:
            raise ValueError("field signal checksum")
        with ZipFile(io.BytesIO(payload)) as archive:
            profiles = json.loads(archive.read("profiles.json"))
            for name, profile in profiles.items():
                data = archive.read(name)
                if len(data) != (1 + profile["count"]) * CHANNELS * LINE.size:
                    raise ValueError("field signal dimensions")
                profile["data"] = data
                profile["model_sha256"] = digest
        return profiles
    except (OSError, KeyError, StopIteration, ValueError, BadZipFile) as exc:
        raise DeviceError("simulation_resource_invalid", "模拟信号资源缺失或损坏，请检查安装文件") from exc


def _time_coordinate(elapsed: float, count: int, alignment: bool) -> float:
    # Continuous alignment sweeps back through the available lamp observations.
    # A long burn stays in the tail of the run and never replays ignition.
    end = count - 1
    if elapsed <= end:
        return elapsed
    width = end if alignment else max(1, count // 4)
    return end - width + abs((elapsed - end) % (2 * width) - width)


def _line(profile, channel: int, plane: int):
    return LINE.unpack_from(profile["data"], (plane * CHANNELS + channel) * LINE.size)


def _project(event, render, metadata):
    """The acquisition mirror reverses the CCD order and pixel order together."""
    generated = hashlib.sha256()
    ccds = []
    for ccd in event.ccds:
        index = ccd["ccd_index"]
        if not 0 <= index < CHANNELS or len(ccd["points"]) != ACQ_POINTS_PER_CCD:
            raise DeviceError("simulation_layout_invalid", "现场模拟信号要求 6 路、每路 2048 点的 CCD 布局")
        mirror = event.details["mirror"]
        points = render(CHANNELS - 1 - index if mirror else index)
        if mirror:
            points.reverse()
        generated.update(struct.pack("<I", index))
        generated.update(LINE.pack(*points))
        peak = max(points)
        ccds.append(dict(ccd, points=points, peak=peak, peak_position=points.index(peak)))
    return replace(event, ccds=ccds, details={**event.details, **metadata,
                                              "simulated_points_sha256": generated.hexdigest()})


def _replay(event, replay, phase, frame_index, cycle_seconds, repeat_index):
    source, request = replay.source, replay.request
    cfg = source.ignition
    dark = phase == "dark"
    count = cfg["dark_count" if dark else "burn_count"]
    seconds = cfg["dark_cyc" if dark else "burn_cyc"]
    ratio = (cycle_seconds or seconds) / seconds
    offset = 0 if dark or request.pre is None else (request.pre - cfg["pre_burn"]) / seconds
    start = frame_index * ratio + offset
    blank = request.kind == "blank"
    # Integrate the overlap with each recorded exposure. Keep the measured noise
    # floor when changing the cycle. Never repeat ignition at the end of a burn.
    weights = {}
    if not dark:
        end = start + ratio
        for i in range(math.floor(start), math.ceil(end)):
            weight = min(i + 1, end) - max(i, start)
            index = int(_time_coordinate(max(i, 0), count, phase == "alignment"))
            weights[index] = weights.get(index, 0) + weight
    dark_index = frame_index % cfg["dark_count"]
    direct = (dark or (len(weights) == 1 and ratio == 1 and not blank))
    # Repeated captures of a singleton and fractional exposures need independent
    # read noise. Use simultaneous residuals of two measured dark frames.
    residual = (not dark and (ratio < 1 or (repeat_index and replay.match["candidate_count"] == 1)))

    def render(channel):
        if dark:
            return list(replay.line("dark", dark_index, channel))
        if direct and not residual:
            return list(replay.line("burn", next(iter(weights)), channel))
        background = [replay.line("dark", i, channel) for i in range(cfg["dark_count"])]
        bias = [sum(values) / len(background) for values in zip(*background)]
        scale = 0.03 if blank else 1.0
        result = [value * (1 - ratio * scale) for value in bias]
        for index, weight in weights.items():
            line = replay.line("burn", index, channel)
            result = [x + y * weight * scale for x, y in zip(result, line)]
        if residual:
            k = (frame_index + repeat_index) % len(background)
            gain = math.sqrt((1 - ratio ** 2) / 2) if ratio < 1 else 0.25
            result = [x + gain * (u - v) for x, u, v in zip(result, background[k], background[k-1])]
        return [max(0, min(SATURATION, round(x))) for x in result]

    return _project(event, render, {
        "simulation_model": "field-replay-v1", "signal_profile": source.role,
        "source_sha256": source.sha, "trajectory": replay.ordinal, "model_sha256": CATALOG_SHA,
        "phase": phase, "phase_frame_index": frame_index, "repeat_index": repeat_index,
        "source_cycle_seconds": seconds, "source_frame_indices": [dark_index] if dark else list(weights),
        "replay_match": replay.match, "raw_replay": bool(direct and not residual),
        "extended": frame_index >= count if dark else start < 0 or start + ratio > count,
    })


def _method_signal(event, signal, phase, frame_index, cycle_seconds, repeat_index, specimen):
    """Use the bundled detector bias and weak field background, plus resolved emission lines."""
    key = f"sample-{event.details['simulation_slot']}"
    profile = _profiles()[key]
    seed = event.details["seed"]
    mirror = event.details["mirror"]
    seconds = cycle_seconds or 1.0
    # Coherent excitation across all channels. Read noise is independent of CCD selection.
    gain = 1 + 0.07 * math.cos(frame_index * 0.6) + random.Random(f"{seed}:{specimen}").uniform(-0.004, 0.004)

    def render(channel):
        bias = _line(profile, channel, 0)
        rng = random.Random(f"{key}:{seed}:{specimen}:{repeat_index}:{phase}:{frame_index}:{channel}")
        noise = rng.randbytes(len(bias))
        points = [base + byte % 5 - 2 for base, byte in zip(bias, noise)]
        if phase == "dark":
            return points
        # The field template belongs to another calibration. It contributes only
        # a faint background, never a second full-strength set of emission lines.
        field = _line(profile, channel, 1 + frame_index % profile["count"])
        emission = [35.0 + value * 0.0005 for value in field]
        detector = CHANNELS - 1 - channel if mirror else channel
        for index, center, rate in signal.peaks:
            if detector != index:
                continue
            if mirror:
                center = len(bias) - 1 - center
            for pixel in range(max(0, round(center) - 7), min(len(bias), round(center) + 8)):
                emission[pixel] += rate * math.exp(-0.5 * ((pixel - center) / 1.25) ** 2)
        return [min(SATURATION, round(base + seconds * gain * value)) for base, value in zip(points, emission)]

    return _project(event, render, {
        "simulation_model": signal.model, "signal_profile": key, "method_sha256": signal.method_sha256,
        "source_sha256": profile["sha256"], "model_sha256": profile["model_sha256"], "raw_replay": False,
        "repeat_index": repeat_index, "phase": phase, "phase_frame_index": frame_index,
    })


def simulate_signal(event: DeviceEvent, *, sample_kind: str, phase: str, frame_index: int,
                    repeat_index: int = 0, cycle_seconds: float | None = None, specimen: int = 0,
                    replay: Replay | MethodSignal | None = None) -> DeviceEvent:
    """Render in physical CCD order before applying the legacy mirror and channel selection."""
    details = event.details
    if event.event_type != "frame" or details.get("transport") != "simulator" or details.get("simulation_model"):
        return event
    if isinstance(replay, MethodSignal):
        return _method_signal(event, replay, phase, frame_index, cycle_seconds, repeat_index, specimen)
    if replay is not None:
        return _replay(event, replay, phase, frame_index, cycle_seconds, repeat_index)
    role = sample_kind if sample_kind in ("alignment", "dispersion") else "sample"
    key = f"{role}-{details['simulation_slot']}"
    profile = _profiles()[key]
    seed = int(details["seed"])
    # A repeat/queue item selects one coherent six-channel trajectory. Noise is
    # independent of selection order, so deselecting a CCD cannot change another.
    # Step by seven (coprime to all three ensemble sizes) so adjacent samples
    # don't reuse the previous sample's second repeat as their first.
    series = (seed + 7 * specimen) % len(profile["gains"])
    gains = profile["gains"][series]
    ratio = (cycle_seconds or profile["seconds"]) / profile["seconds"]
    time = _time_coordinate(frame_index * ratio, len(gains), role == "alignment")
    first = int(time)
    second = min(first + 1, len(gains) - 1)
    weight = time - first
    # No labelled blank was available. Retain the weak excitation scenario,
    # scaling only net emission, never the sensor baseline.
    scale = ratio * (0.03 if sample_kind == "blank" else 1.0)

    def render(channel):
        bias = _line(profile, channel, 0)
        rng = random.Random(f"{key}:{seed}:{specimen}:{repeat_index}:{phase}:{frame_index}:{channel}")
        # The difference of two uniform bytes has standard deviation sqrt(65535/6).
        noise = rng.randbytes(2 * len(bias))
        sigma = profile["sigma"][channel] / (65535 / 6) ** 0.5
        background = (base + (u - v) * sigma for base, u, v in zip(bias, noise[::2], noise[1::2]))
        if phase == "dark":
            points = [round(value) for value in background]
        else:
            left = _line(profile, channel, first + 1)
            right = _line(profile, channel, second + 1)
            a = scale * (1 - weight) * gains[first][channel]
            b = scale * weight * gains[second][channel]
            points = [min(SATURATION, round(base + x * a + y * b))
                      for base, x, y in zip(background, left, right)]
        return points

    return _project(event, render, {
        "simulation_model": MODEL, "signal_profile": key, "trajectory": series,
        "source_sha256": profile["sha256"], "model_sha256": profile["model_sha256"],
        "repeat_index": repeat_index,
        "phase": phase, "phase_frame_index": frame_index,
    })
