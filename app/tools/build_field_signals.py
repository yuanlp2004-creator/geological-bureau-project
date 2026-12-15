"""Rebuild/check the simulator's numeric templates. Offline only: NumPy and the S08 Jet reader."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from backend.modules.legacy_migration.sources import _source_snapshot
from backend.modules.spectrum_migration.parsing import SpectrumParser
from backend.modules.spectrum_migration.reader import SpectrumAccessReader

OUTPUT = APP / "backend/resources/simulator/field-signals.zip"
# The three slots are simulation scenarios, not a calibration from degrees to nm.
SOURCES = {
    "sample": (
        "586C8B5D5844AB7BD41727D8FD448F825D6AB61F683BB113CA9AB2CECF0C783E",
        "447F9DBA13801C0FD7C930276EBCA5C2290D8BF89F284AB12330DAAE3D5DE021",
        "20B72C989830ABF791288812B925AAE7945CDBB019159B94860C0774D2C143F8",
    ),
    "dispersion": (
        "9167AD7C67B9BC41620FC272D05493976E7326B168A52DA9ED10A8B09C4E1CFE",
        "4B89DA5AA554F38173FCE9F79E7CD8F9A74CE816270CD7D1A3259854FB15BE19",
        "B85F0CA4597CAE49A7CBBE4F51169CEF13EEB117B9DE52D0AE80F4DDE060B04C",
    ),
    "alignment": (
        "1225CF66DF4841D52DCB35EF118497BAB2C2167C36F95B3856EBEE69D1D9CEF2",
        "B587ED355BE218F1167DB7CF5768573F38922C8B1F2F10706315A54409443C07",
        "1A75870C54B918A66A7BD928F17C7C4253F6DAAC4EB666F0BFE8C5878191A741",
    ),
}
# Independent file from the following day. Never included in the package.
HOLDOUT = "D6CA0336A93DF14DFF51DF2CF7F372896D564EBEA1521F56D0FAB5AACA57EE9D"


def read_series(digest: str):
    root = APP.parent / "SpecFile"
    with (root / "文件来源清单.csv").open(encoding="utf-8-sig") as handle:
        entry = next(row for row in csv.DictReader(handle) if row["SHA256"] == digest)
    path = root / entry["SpecFile路径"]
    before = _source_snapshot(path)
    if before["sha256"].upper() != digest or before["size"] != int(entry["大小（字节）"]):
        raise ValueError(f"Source does not match inventory: {digest}")
    access, _ = SpectrumAccessReader().read(path, before)
    try:
        data = SpectrumParser._normalize(access, path.suffix[1:].lower())
    finally:
        bundle = Path(access["_streaming_bundle"]).resolve()
        if bundle.parent == Path(tempfile.gettempdir()).resolve() and bundle.name.startswith("geospectrum-s08-"):
            shutil.rmtree(bundle)
    layout = data["layout"]
    if (before != _source_snapshot(path) or layout["ccd_indices"] != list(range(6))
            or layout["points_per_ccd"] != 2048 or layout["frame_count"] != 3 or layout["ccds_per_frame"] != 2):
        raise ValueError(f"Changed or incompatible source: {digest}")
    # Keep only identified, intact repeats in the two precision runs.
    label = {SOURCES["sample"][0]: "D20", HOLDOUT: "D1A"}.get(digest)
    rows = [r for r in data["_records"] if not r["bad_frame_indices"] and (not label or r["sample_name"] == label)]
    def stack(phase):
        return np.stack([np.frombuffer(r[f"{phase}_adcs_blob"], "<u2").reshape(-1, 6, 2048) for r in rows])
    return stack("burn"), stack("dark"), data["ignition"]["burn_cyc"]


def templates(digest):
    burn, dark, seconds = read_series(digest)
    # Estimate fixed pattern separately from temporal noise. For Gaussian readout
    # noise, median(|x[t]-x[t-1]|) = sqrt(2) * 0.67449 * sigma.
    bias = np.median(dark, axis=(0, 1))
    sigma = np.median(np.abs(np.diff(dark.astype(float), axis=1)), axis=(0, 1, 3)) / 0.95387255
    if len(burn) > 1:
        # Preserve each pixel's evolution across the burn. Keep coherent fluctuations
        # as six simultaneous gains per frame, never as identifiable sample records.
        base = np.median(burn, axis=0)
        level = burn.mean(axis=-1) - bias.mean(axis=-1)
        gains = level / np.maximum(1, base.mean(axis=-1) - bias.mean(axis=-1))
    else:
        # Single WDT: smooth along time only. Do not blur narrow peaks across pixels.
        padded = np.pad(burn[0].astype(float), ((1, 1), (0, 0), (0, 0)), mode="edge")
        base = (padded[:-2] + 2 * padded[1:-1] + padded[2:]) / 4
        gains = np.ones((1, len(base), 6))
    metadata = dict(sha256=digest.lower(), seconds=seconds, count=len(base),
                    sigma=sigma.round(4).tolist(), gains=gains.clip(min=0).round(5).tolist())
    # plane 0 is the dark offset, followed by dark-subtracted burn frames.
    planes = np.concatenate([bias[None], np.maximum(0, base - bias)])
    return metadata, np.rint(planes).astype("<u2").tobytes()


def build():
    out = io.BytesIO()
    with ZipFile(out, "w") as archive:
        profiles = {}
        for role, sources in SOURCES.items():
            for index, digest in enumerate(sources):
                key = f"{role}-{index}"
                profiles[key], payload = templates(digest)
                archive.writestr(ZipInfo(key), payload, compress_type=ZIP_DEFLATED)
                print(key, digest, len(profiles[key]["gains"]), flush=True)
        archive.writestr(ZipInfo("profiles.json"), json.dumps(profiles, separators=(",", ":"), allow_nan=False),
                         compress_type=ZIP_DEFLATED)
    return out.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="Replace the generated resource, then update its manifest separately")
    if parser.parse_args().write:
        OUTPUT.write_bytes(build())
    elif build() != OUTPUT.read_bytes():
        raise SystemExit("Field templates are stale")
    print(OUTPUT.stat().st_size, hashlib.sha256(OUTPUT.read_bytes()).hexdigest().upper())
