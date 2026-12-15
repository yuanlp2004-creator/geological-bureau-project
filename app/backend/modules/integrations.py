"""Raw integration evidence for one physical CCD, shared by capture and file viewing."""

from __future__ import annotations

import hashlib
import struct
from base64 import b64encode
from typing import Any, Literal


Phase = Literal["burn", "dark"]


class MissingFrames(ValueError):
    """A phase is incomplete or its stored byte count does not match the layout."""


class DamagedFrame(ValueError):
    """A stored frame failed its shape or integrity check."""


class IntegrationTrace:
    """Collect either one column of ADC readings or a contiguous little-endian frame set."""

    def __init__(self, width: int, point: int | None):
        self.width = width
        self.point = point
        self._counts: dict[Phase, int] = {}
        self._rows: list[dict[str, Any]] = []
        self._data = bytearray()

    def _append(self, phase: Phase, index: int, value: int) -> None:
        self._rows.append({"phase": phase, "integration": index + 1, "value": value})

    def add_frames(self, phase: Phase, frames: list[dict], expected: int) -> None:
        if [frame["frame_index"] for frame in frames] != list(range(expected)):
            raise MissingFrames(phase)
        for index, frame in enumerate(frames):
            values = frame.get("points") or []
            if frame.get("damaged") or len(values) != self.width:
                raise DamagedFrame(phase)
            if self.point is None:
                self._data.extend(struct.pack(f"<{self.width}H", *values))
            else:
                self._append(phase, index, values[self.point])
        self._counts[phase] = expected

    def add_interleaved(
        self, phase: Phase, blob: bytes, expected: int, digest: str | None, *, ccd: int, ccd_count: int
    ) -> None:
        """Check the complete source, but read only the selected column or band."""
        stride = ccd_count * self.width * 2
        if len(blob) != expected * stride:
            raise MissingFrames(phase)
        if digest and hashlib.sha256(blob).hexdigest() != digest:
            raise DamagedFrame(phase)
        for index in range(expected):
            start = index * stride + ccd * self.width * 2
            if self.point is None:
                self._data.extend(blob[start:start + self.width * 2])
            else:
                self._append(phase, index, struct.unpack_from("<H", blob, start + self.point * 2)[0])
        self._counts[phase] = expected

    def __bool__(self) -> bool:
        return bool(self._rows or self._data)

    def details(self) -> dict[str, Any]:
        counts = {"burn_count": self._counts["burn"], "dark_count": self._counts["dark"]}
        if self.point is None:
            return counts | {"point_count": self.width, "frames_base64": b64encode(self._data).decode("ascii")}
        return counts | {"point_index": self.point, "rows": self._rows}
