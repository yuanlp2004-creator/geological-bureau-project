import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

root = Path(sys.argv[1]).resolve()
if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith("geospectrum-r4-"):
    raise ValueError("Expected the temporary database created by this browser replay")
source_sha = sys.argv[2]
assert source_sha.lower() == "db09294199d9f49ee2dfb7e17e9dd58f35048b742c06cea2caf93f4f1329f3aa"
output = []
with sqlite3.connect(root / "geospectrum.sqlite3") as database:
    database.row_factory = sqlite3.Row
    for band, angle, name in [(93, 17, "S0"), (94, 4, "S1")]:
        def record():
            return database.execute(
                "SELECT id, sample_name, details_json, burn_sha256, dark_sha256, burn_adcs_blob, dark_adcs_blob "
                "FROM spectrum_bands WHERE source_sha256=? AND band_id=? AND format='cmt'",
                (source_sha,band)).fetchone()
        before = record()
        assert before is not None and before["sample_name"] == name
        metadata = json.loads(before["details_json"])
        assert metadata.get("angle_deg") is None
        metadata["angle_deg"] = angle
        updated = database.execute("UPDATE spectrum_bands SET details_json=? WHERE id=?",
                                   (json.dumps(metadata,ensure_ascii=False),before["id"]))
        assert updated.rowcount == 1
        after = record()
        for phase in ("burn","dark"):
            field = phase + "_adcs_blob"
            hash_field = phase + "_sha256"
            assert before[field] == after[field]
            assert hashlib.sha256(after[field]).hexdigest() == before[hash_field] == after[hash_field]
        output.append({"record":band,"synthetic_angle_label":angle,"sample_name":name,
                       "unchanged_burn_sha":after["burn_sha256"],"unchanged_dark_sha":after["dark_sha256"]})
print(json.dumps(output))
