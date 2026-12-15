"""CCD exposure arithmetic shared by capture, legacy display and dispersion.

The inputs are decoded, equal-width frames. Source-specific checks and handling
of incomplete live runs stay with the caller. Store exactly one little-endian
single per point, matching the precision of the historical full-band mean.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence


LOW_AVERAGE = 0.1
Frames = Sequence[Sequence[int]]


def mean_blob(burns: Frames, darks: Frames, burn_cycle: float, dark_cycle: float) -> bytes:
    width = len(burns[0])
    burn_time = len(burns) * burn_cycle
    dark_time = len(darks) * dark_cycle
    means = []
    for index, column in enumerate(zip(*burns, strict=True)):
        background = sum(frame[index] for frame in darks) / dark_time if darks else 0.0
        means.append(max(LOW_AVERAGE, sum(column) / burn_time - background))
    return struct.pack(f"<{width}f", *means)


def mean_points(burns: Frames, darks: Frames, burn_cycle: float, dark_cycle: float) -> list[float]:
    blob = mean_blob(burns, darks, burn_cycle, dark_cycle)
    return list(struct.unpack(f"<{len(burns[0])}f", blob))
