import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import sys


repo = Path(__file__).resolve().parents[7]
app = repo / "app"
sys.path.insert(0, str(app))
from backend.modules.spectrum_migration.reader import SpectrumAccessReader

source_dir = repo / "Spec Source" / "Bin" / "DATA"
output = Path(os.environ.get("CURVES_REPLAY_OUTPUT", app / ".local" / "test-runs" / "seven-same-file-curves"))
files = {
    "WDT": "20141029_测试.wdt",
    "EDT": "20141029_测试.edt",
    "CDT": "测试15-5_20170509_[2-16].cdt",
    "CMT": "测试15-5_20170509_[2-16].cmt",
}
sample_points = (1, 2, 101, 301, 601, 615, 801, 1024, 1434, 2048)


def scalar(row, name):
    value = next((value for key, value in row.items() if key.lower() == name.lower()), None)
    return value.get("value", value) if isinstance(value, dict) else value


def unpack_columns(row):
    arrays = {}
    for name, format_code in {"CcdAvgs": "f", "BurnAdcs": "H", "DarkAdcs": "H"}.items():
        metadata = scalar(row, name)
        if isinstance(metadata, dict):
            blob = Path(metadata["path"]).read_bytes() if "path" in metadata else base64.b64decode(metadata["base64"])
            arrays[name] = struct.unpack(f"<{len(blob) // struct.calcsize(format_code)}{format_code}", blob)
    return arrays


def source_schema(source, tables, reader):
    schema = {}
    possible_angles = []
    for table, rows in tables.items():
        names = sorted(set().union(*(row.keys() for row in rows)))
        possible_angles.extend(
            f"{table}.{field}" for field in names
            if any(term in field.lower() for term in ("angle", "rotat", "turn", "转角", "角度"))
        )
        schema[table] = {"rows": len(rows), "columns": names}
    return {
        "filename": source.name,
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest().upper(),
        "tables": schema,
        "possibleAngleFields": sorted(possible_angles),
        "reader": reader,
    }


def source_points(source, tables, source_hash):
    layout = tables["LAYOUT"][0]
    ignition = (tables.get("MTD_BURN") or [layout])[0]
    count = int(scalar(layout, "CcdCount"))
    points = int(scalar(layout, "PointsPerCcd"))
    burns = int(scalar(ignition, "BurnCount") or 0)
    darks = int(scalar(ignition, "DarkCount") or 0)
    burn_cycle = float(scalar(ignition, "BurnCyc") or 0)
    dark_cycle = float(scalar(ignition, "DarkCyc") or 0)
    frame_width = count * points
    rows = []
    for row in tables["CCD_BAND"][:2]:
        arrays = unpack_columns(row)
        slots = {}
        for ccd in (1, 2):
            slot = {}
            for point in sample_points:
                index = (ccd - 1) * points + (point - 1)
                info = {}
                if "CcdAvgs" in arrays:
                    info["storedMean"] = arrays["CcdAvgs"][index]
                if "BurnAdcs" in arrays:
                    raw_burn = [arrays["BurnAdcs"][cycle * frame_width + index] for cycle in range(burns)]
                    raw_dark = (
                        [arrays["DarkAdcs"][cycle * frame_width + index] for cycle in range(darks)]
                        if "DarkAdcs" in arrays else []
                    )

                    def old_average(first, last):
                        burn = sum(raw_burn[first - 1:last]) / ((last - first + 1) * burn_cycle)
                        dark = sum(raw_dark) / (len(raw_dark) * dark_cycle) if raw_dark else 0
                        return struct.unpack("<f", struct.pack("<f", max(0.1, burn - dark)))[0]

                    info.update({"rawBurn": raw_burn, "rawDark": raw_dark, "legacyAvg-all": old_average(1, burns),
                                 "legacyAvg-3-5": old_average(3, 5) if burns >= 5 else None})
                slot[point] = info
            slots[ccd] = slot
        rows.append({"keys": [scalar(row, field) for field in ("BandId", "SampNo", "SampName", "BandName", "LongName", "AngleDeg")],
                     "slots": slots})
    return {
        "filename": source.name,
        "sha256": source_hash,
        "count": len(tables["CCD_BAND"]),
        "layout": {name: scalar(layout, name) for name in ("FrameCount", "CcdsPerFrame", "CcdCount", "PointsPerCcd", "PointWidth")},
        "windows": {"burns": burns, "darks": darks, "burnPeriod": burn_cycle, "darkPeriod": dark_cycle},
        "rows": rows,
    }


def read_source(name):
    source = source_dir / name
    access, runtime = SpectrumAccessReader().read(source, {"size": source.stat().st_size})
    try:
        tables = {table.upper(): rows for table, rows in access["tables"].items()}
        schema = source_schema(source, tables, runtime["reader"])
        return schema, source_points(source, tables, schema["source_sha256"])
    finally:
        shutil.rmtree(access["_streaming_bundle"])


def save(name, value):
    (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    output.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        items = list(pool.map(read_source, files.values()))
    sources = [schema for schema, _ in items]
    assert not any(source["possibleAngleFields"] for source in sources)
    save("old-angle-schema.json", sources)
    save("raw-points.json", {kind: points for kind, (_, points) in zip(files, items)})
