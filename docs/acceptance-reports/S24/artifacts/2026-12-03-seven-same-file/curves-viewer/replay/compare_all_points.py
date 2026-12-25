"""Compare all four imported files with independent float32 expectations from Jet BLOBs."""

import base64
from collections import Counter
from contextlib import suppress
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

from read_legacy import SpectrumAccessReader, files, output, scalar, source_dir
from backend.config import AppConfig
from backend.modules.legacy_migration.opening import open_legacy_file
from backend.runtime import Runtime


EXPECTED_HASHES = {
    "WDT": "1FE6C123C105F832CD8FB0F299BF6C2F19DFF49CDE81B7527A6885E14E8F5FDE",
    "EDT": "00A10A003858697B964183A4BE2EA6CA6AD770F77A9B8CA0586AC0162AFF15D0",
    "CDT": "7577636404E2233BFF7CEAC48E7723DC32942411FE60BE26A37E90FDA27464D1",
    "CMT": "DB09294199D9F49EE2DFB7E17E9DD58F35048B742C06CEA2CAF93F4F1329F3AA",
}
SOURCE_COLUMNS = {
    "CcdAvgs": ("mean_blob", "mean_sha256"),
    "BurnAdcs": ("burn_adcs_blob", "burn_sha256"),
    "DarkAdcs": ("dark_adcs_blob", "dark_sha256"),
}
GUI_ANCHORS = {
    "WDT": [
        ("default", 1, 1, 101, 259.8, 1, "35-wdt-point101-1.png"),
        ("default", 1, 1, 613, 12112.8, 1, "34-wdt-615-1.png"),
    ],
    "EDT": [
        ("default", 1, 1, 101, 259.8, 1, "54-edt-101-1.png"),
        ("3-5", 1, 1, None, 15748, 0, "57-edt-applied-1.png"),
    ],
    "CDT": [("default", 2, 2, 1065, 140.4, 1, "29-cdt-zoom-1.png")],
    "CMT": [("default", 1, 1, None, 14540, 0, "61-cmt-view-1.png")],
}


def sha_bytes(content):
    return hashlib.sha256(content).hexdigest()


def sha_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest().upper()


def source_blob(row, field):
    meta = scalar(row, field)
    if meta is None:
        return None
    return Path(meta["path"]).read_bytes() if "path" in meta else base64.b64decode(meta["base64"])


def replace_bad(frames, index, *, burn):
    assert len(frames) > 1 and 0 <= index < len(frames)
    frames = frames.copy()
    if burn and 0 < index < len(frames) - 1:
        frames[index] = (frames[index - 1].astype(np.int32) + frames[index + 1]) // 2
    else:
        frames[index] = frames[index - 1 if index == len(frames) - 1 else index + 1]
    return frames


def reference_values(blobs, ccd_count, point_count, acquisition, bad):
    if "CcdAvgs" in blobs:
        return {"default": np.frombuffer(blobs["CcdAvgs"], dtype="<f4").reshape((ccd_count, point_count))}
    burns, darks, burn_cycle, dark_cycle = acquisition
    assert burns >= 5 and burn_cycle > 0 and (not darks or dark_cycle > 0)
    burn = np.frombuffer(blobs["BurnAdcs"], dtype="<u2").reshape(burns, ccd_count, point_count)
    dark = np.frombuffer(blobs.get("DarkAdcs", b""), dtype="<u2").reshape(darks, ccd_count, point_count)
    if bad > 0:
        burn = replace_bad(burn, bad - 1, burn=True)
    elif bad < 0:
        dark = replace_bad(dark, -bad - 1, burn=False)
    dark_current = dark.sum(axis=0, dtype=np.int64) / (darks * dark_cycle) if darks else 0
    output_by_exposure = {}
    for label, start, end in (("default", 1, burns), ("3-5", 3, 5)):
        total = burn[start - 1:end].sum(axis=0, dtype=np.int64)
        result = total / ((end - start + 1) * burn_cycle) - dark_current
        output_by_exposure[label] = np.maximum(result, 0.1).astype("<f4")
    return output_by_exposure


class ReferenceReader(SpectrumAccessReader):
    """Compute the independent reference before handing the same raw Jet extraction to normal staging."""

    def read(self, source, snapshot):
        access, diagnostics = super().read(source, snapshot)
        try:
            tables = {table.upper(): rows for table, rows in access["tables"].items()}
            layout = tables["LAYOUT"][0]
            ignition = (tables.get("MTD_BURN") or [layout])[0]
            physical = [index + 1 for index in source_blob(layout, "CcdIndexs")]
            count = int(scalar(layout, "CcdCount"))
            points = int(scalar(layout, "PointsPerCcd"))
            acquisition = (
                int(scalar(ignition, "BurnCount") or 0), int(scalar(ignition, "DarkCount") or 0),
                float(np.float32(float(scalar(ignition, "BurnCyc") or 0))),
                float(np.float32(float(scalar(ignition, "DarkCyc") or 0))),
            )
            rows = tables["CCD_BAND"]
            assert len(rows) == 120 and count == 5 and points == 2048 and physical == [1, 2, 3, 5, 6]
            self.metadata = {"records": len(rows), "physical_ccds": physical, "points_per_ccd": points,
                             "burn_frames": acquisition[0], "dark_frames": acquisition[1],
                             "burn_cycle_seconds": acquisition[2], "dark_cycle_seconds": acquisition[3],
                             "reader": diagnostics["reader"]}
            self.rows = []
            for row in rows:
                bad = int(scalar(row, "ErrIndex") or 0)
                blobs = {key: blob for key in SOURCE_COLUMNS if (blob := source_blob(row, key)) is not None}
                values = reference_values(blobs, count, points, acquisition, bad)
                self.rows.append({
                    "band_id": int(scalar(row, "BandId")),
                    "err_index": bad,
                    "source_blob_sha256": {key: sha_bytes(blob) for key, blob in blobs.items()},
                    "values": values,
                })
            return access, diagnostics
        except BaseException:
            with suppress(OSError):
                shutil.rmtree(access["_streaming_bundle"])
            raise


class Comparison:
    def __init__(self):
        self.points = 0
        self.differences = 0
        self.maximum = 0.0
        self.source = hashlib.sha256()
        self.observed = hashlib.sha256()
        self.first_mismatch = []

    def add(self, expected, observed, band, ccd):
        assert expected.shape == observed.shape == (2048,)
        assert np.isfinite(expected).all() and np.isfinite(observed).all()
        delta = np.abs(observed - expected.astype(np.float64))
        self.points += len(delta)
        self.differences += int(np.count_nonzero(delta))
        self.maximum = max(self.maximum, float(delta.max()))
        self.source.update(expected.tobytes())
        self.observed.update(observed.astype("<f4").tobytes())
        for i in np.flatnonzero(delta)[: max(0, 8 - len(self.first_mismatch))]:
            self.first_mismatch.append({
                "band": band, "physical_ccd": ccd, "point": int(i) + 1,
                "jet_delphi": float(expected[i]), "geospectrum": float(observed[i]), "absolute_delta": float(delta[i]),
            })

    def summary(self):
        return {
            "compared_points": self.points, "different_points": self.differences, "max_absolute_delta": self.maximum,
            "jet_delphi_float32_sha256": self.source.hexdigest(), "geospectrum_float32_sha256": self.observed.hexdigest(),
            "first_mismatches": self.first_mismatch,
        }


def compare_file(runtime, actor, kind, original, isolated_dir):
    start = perf_counter()
    original_sha = sha_file(original)
    assert original_sha == EXPECTED_HASHES[kind], f"Unexpected input checksum: {original}"
    staged = isolated_dir / original.name
    shutil.copyfile(original, staged)
    assert sha_file(staged) == original_sha
    migration = runtime.spectrum_migration_service()
    reference = ReferenceReader()
    migration.reader = reference
    opened = open_legacy_file(str(staged), "spectra", actor,
                              methods=runtime.legacy_migration_service(), spectra=migration,
                              results=runtime.result_migration_service())
    records = list(zip(opened["record_ids"], reference.rows, strict=True))
    assert opened["source_sha256"].upper() == original_sha and len(records) == 120
    modes = {"default": Comparison()}
    if kind != "CDT":
        modes["3-5"] = Comparison()
    blob_checks = Counter()
    anchors = []
    spectrum = runtime.spectrum_viewer_service()
    for record_id, raw_record in records:
        with runtime.database.read() as connection:
            imported = migration.source_record(connection, record_id)
        for source_key, source_sha in raw_record["source_blob_sha256"].items():
            column, hash_column = SOURCE_COLUMNS[source_key]
            assert sha_bytes(imported[column]) == source_sha == imported[hash_column]
            blob_checks[source_key] += 1
        band = raw_record["band_id"]
        for exposure, comparison in modes.items():
            first, last = (3, 5) if exposure == "3-5" else (1, reference.metadata["burn_frames"])
            interval = {} if kind == "CDT" else {"exposure_start": first, "exposure_end": last}
            for slot, physical in enumerate(reference.metadata["physical_ccds"]):
                detail = spectrum.get(f"raw:{record_id}", ccd=slot, intensity_mode="legacy_2_0_2",
                                      detail="summary", **interval)
                assert detail["band_id"] == band and detail["source_sha256"] == opened["source_sha256"]
                assert detail["ccd"]["index"] + 1 == physical
                if interval:
                    assert detail["exposure_segment"] == {"start": first, "end": last, "count": last - first + 1}
                points = detail["ccd"]["points"]
                assert [point["point_index"] for point in points] == list(range(2048))
                actual = np.fromiter((point["value"] for point in points), dtype=np.float64, count=2048)
                expected = raw_record["values"][exposure][slot]
                comparison.add(expected, actual, band, physical)
                for anchor in GUI_ANCHORS[kind]:
                    label, record, ccd, point, shown, digits, screenshot = anchor
                    if (label, record, ccd) == (exposure, band, physical):
                        old_value = float(expected.max() if point is None else expected[point - 1])
                        new_value = float(actual.max() if point is None else actual[point - 1])
                        assert round(old_value, digits) == shown, (kind, anchor, old_value)
                        anchors.append({
                            "statistic": "full_ccd_peak_for_y_axis_at_1x" if point is None else "cursor_intensity",
                            "exposure": label, "band": record, "physical_ccd": ccd, "point": point,
                            "old_gui_display": shown, "independent": old_value,
                            "geospectrum": new_value, "old_gui_image": screenshot,
                        })
    comparisons = {label: comparison.summary() for label, comparison in modes.items()}
    assert all(mode["compared_points"] == 120 * 5 * 2048 for mode in comparisons.values())
    assert len(anchors) == len(GUI_ANCHORS[kind])
    assert sha_file(original) == sha_file(staged) == original_sha
    return {
        "name": original.name, "source_sha256": original_sha, "source_unchanged": True,
        "layout": reference.metadata, "err_index_histogram": dict(Counter(row["err_index"] for _, row in records)),
        "verified_imported_blob_hashes": dict(blob_checks), "comparison": comparisons, "old_gui_anchors": anchors,
        "elapsed_seconds": round(perf_counter() - start, 3),
    }


def main():
    output.mkdir(parents=True, exist_ok=True)
    report = {
        "scope": "Independent vectorized uCcdBand.CalAllAvgs or Access CcdAvgs, versus current checkout SpectrumViewerService.get(raw, legacy_2_0_2, summary)",
        "import": "Normal open_legacy_file and SpectrumMigrationService staging/commit. One real Jet extraction per source file supplies raw BLOBs to the independent reference before normal parsing.",
        "physical_ccd_order": [1, 2, 3, 5, 6],
        "hash_order": "source record index, then installed physical CCD order, then 1-based CCD point; little-endian float32",
        "old_gui_scope": "Only the listed photographed points are verified against the old running UI. Other legacy reference points were independently evaluated from Jet BLOB and old code.",
        "files": {},
    }
    with TemporaryDirectory(prefix="geospectrum-bulk-spectrum-") as bundle:
        isolated_dir = Path(bundle)
        config = AppConfig(data_dir=isolated_dir)
        config.ensure_directories()
        runtime = Runtime(config)
        runtime.database.initialize()
        username, password = "bulk-spectrum-review", "isolated-review-password"
        runtime.auth_service.bootstrap(username, password)
        _, session = runtime.auth_service.login(username, password)
        for kind, name in files.items():
            result = compare_file(runtime, session.user_id, kind, source_dir / name, isolated_dir)
            report["files"][kind] = result
            print(kind, {label: {k: comparison[k] for k in ("compared_points", "different_points", "max_absolute_delta")}
                         for label, comparison in result["comparison"].items()}, flush=True)
    comparisons = [mode for file in report["files"].values() for mode in file["comparison"].values()]
    report["totals"] = {
        "compared_points": sum(mode["compared_points"] for mode in comparisons),
        "different_points": sum(mode["different_points"] for mode in comparisons),
        "max_absolute_delta": max(mode["max_absolute_delta"] for mode in comparisons),
    }
    (output / "bulk-spectrum-compare.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if report["totals"]["different_points"]:
        raise SystemExit("Nonzero comparison differences. Inspect bulk-spectrum-compare.json.")


if __name__ == "__main__":
    main()
