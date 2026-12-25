"""Compare the untouched CMT with the first, edited legacy working copy."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from read_legacy import SpectrumAccessReader, output, repo, scalar


name = "测试15-5_20170509_[2-16].cmt"
original = repo / "Spec Source" / "Bin" / "DATA" / name
working = repo / "app" / ".local" / "runtime" / "same-file-old-20261203" / "DATA" / name
batch = Path(__file__).resolve().parents[2]
page_archive = batch / "legacy" / "旧CMT工作副本变更页.zip"


def snapshot(source, path_label=None):
    stat = source.stat()
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "path": path_label if path_label is not None else source.relative_to(repo).as_posix(),
        "sha256": digest,
        "bytes": stat.st_size,
        "modified_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        "mtime_ns": stat.st_mtime_ns,
    }


def restore_working_copy(directory, source_identity):
    restored = directory / name
    archive_label = page_archive.relative_to(repo).as_posix()
    with ZipFile(page_archive) as patch:
        manifest = json.loads(patch.read("manifest.json").decode("utf-8-sig"))
        assert manifest["source"] == name
        assert manifest["size"] == source_identity["bytes"]
        assert manifest["original_sha256"] == source_identity["sha256"]
        page_size = manifest["page_size"]
        offsets = manifest["changed_byte_offsets"]
        assert page_size == 4096 and len(offsets) == len(set(offsets)) and offsets
        assert all(isinstance(offset, int) and offset % page_size == 0
                   and 0 <= offset <= manifest["size"] - page_size for offset in offsets)
        assert sorted(patch.namelist()) == sorted(["manifest.json", *[f"{offset}.bin" for offset in offsets]])
        shutil.copyfile(original, restored)
        with restored.open("r+b") as stream:
            for offset in offsets:
                entry = f"{offset}.bin"
                assert patch.getinfo(entry).file_size == page_size
                page = patch.read(entry)
                assert len(page) == page_size
                stream.seek(offset)
                stream.write(page)
    identity = snapshot(restored, f"{archive_label} + original (system temporary copy)")
    assert identity["bytes"] == manifest["size"]
    assert identity["sha256"] == manifest["tested_working_copy_after_sha256"]
    return restored, identity, {
        "mode": "restored_from_archive",
        "archive": archive_label,
        "page_size": page_size,
        "page_offsets": offsets,
    }


def read_source(source, source_identity):
    access, diagnostics = SpectrumAccessReader().read(source, {"size": source_identity["bytes"]})
    return access, diagnostics["reader"]


def inspect_blob(meta):
    assert meta["kind"] == "blob_file"
    value = Path(meta["path"]).read_bytes()
    computed = hashlib.sha256(value).hexdigest()
    assert computed == meta["sha256"] and len(value) == meta["byte_length"]
    return value, {"sha256": computed, "bytes": len(value)}


def compare_table(table, left, right):
    if table == "CCD_BAND":
        left = {int(scalar(row, "BandId")): row for row in left}
        right = {int(scalar(row, "BandId")): row for row in right}
    else:
        left, right = dict(enumerate(left, 1)), dict(enumerate(right, 1))
    assert left.keys() == right.keys(), (table, left.keys(), right.keys())
    column_counts = Counter()
    changed_columns = Counter()
    blob_summary = {}
    changed = []
    for key in sorted(left):
        before, after = left[key], right[key]
        assert before.keys() == after.keys(), (table, key, before.keys(), after.keys())
        modified = {}
        for field, left_value in before.items():
            right_value = after[field]
            column_counts[field] += 1
            if isinstance(left_value, dict) and left_value.get("kind") == "blob_file":
                old_blob, old_evidence = inspect_blob(left_value)
                new_blob, new_evidence = inspect_blob(right_value)
                if field not in blob_summary:
                    blob_summary[field] = {
                        "compared_count": 0, "unchanged_count": 0, "before_bytes": 0, "after_bytes": 0,
                        "before_stream": hashlib.sha256(), "after_stream": hashlib.sha256(),
                    }
                evidence = blob_summary[field]
                evidence["compared_count"] += 1
                evidence["unchanged_count"] += int(old_blob == new_blob)
                evidence["before_bytes"] += len(old_blob)
                evidence["after_bytes"] += len(new_blob)
                evidence["before_stream"].update(old_blob)
                evidence["after_stream"].update(new_blob)
                if old_blob != new_blob:
                    modified[field] = {"before": old_evidence, "after": new_evidence}
            elif left_value != right_value:
                modified[field] = {"before": scalar(before, field), "after": scalar(after, field)}
        if modified:
            changed_columns.update(modified.keys())
            changed.append({"row_key": key, "fields": modified})

    for evidence in blob_summary.values():
        evidence["before_concatenated_sha256"] = evidence.pop("before_stream").hexdigest()
        evidence["after_concatenated_sha256"] = evidence.pop("after_stream").hexdigest()
    return {
        "row_key": "BandId" if table == "CCD_BAND" else "table position (one-based)",
        "row_count_before": len(left),
        "row_count_after": len(right),
        "compared_field_values": dict(column_counts),
        "changed_records": len(changed),
        "changed_column_counts": dict(changed_columns),
        "full_blob_comparisons": blob_summary,
        "diffs": changed,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--from-archive", action="store_true",
                        help="Restore from the retained page archive even when the old working file is present.")
    args = parser.parse_args()
    manifest_path = batch / "同文件清单.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    prior = next(row for row in manifest["original_and_working_input"] if row["original"]["path"] == original.relative_to(repo).as_posix())
    old_source = snapshot(original)
    assert prior["identical"] and prior["original"]["sha256"] == prior["working_copy"]["sha256"] == old_source["sha256"]
    with ExitStack() as cleanup:
        if args.from_archive or not working.is_file():
            directory = Path(cleanup.enter_context(TemporaryDirectory(prefix="geospectrum-cmt-patch-")))
            edited, edited_source, input_source = restore_working_copy(directory, old_source)
        else:
            edited, edited_source = working, snapshot(working)
            input_source = {"mode": "actual_working_copy", "path": edited_source["path"]}
        assert edited_source["sha256"] != old_source["sha256"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(read_source, source, identity)
                       for source, identity in ((original, old_source), (edited, edited_source))]
            access_sources = []
            for future in futures:
                access, reader = future.result()
                cleanup.callback(shutil.rmtree, access["_streaming_bundle"])
                access_sources.append((access["tables"], reader))
        (left, reader), (right, reader_working) = access_sources
        assert left.keys() == right.keys()
        tables = {table: compare_table(table, left[table], right[table]) for table in sorted(left)}
        assert snapshot(original) == old_source and snapshot(edited, edited_source["path"]) == edited_source

    report = {
        "recorded_at_start": prior,
        "baseline_original_now": old_source,
        "edited_working_copy_now": edited_source,
        "working_copy_input": input_source,
        "unchanged_during_readback": True,
        "readers": [reader, reader_working],
        "comparison": "Jet schema and exact scalar values; each Jet-extracted BLOB compared byte-for-byte and hashed in record order",
        "legacy_actions_reported": "The old GUI committed a three-line SAM (1/2/3, one repeat each) into the working CMT.",
        "code_reference": "Spec Source/Source/Common/uDbPack.pas:2024 TDbCcdCdt.SetSamps",
        "tables": tables,
    }
    output.mkdir(parents=True, exist_ok=True)
    target = output / "旧CMT工作副本前后.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print({table: {"rows": summary["row_count_after"], "changed_rows": summary["changed_records"],
                   "changed_columns": summary["changed_column_counts"]}
           for table, summary in tables.items()})


if __name__ == "__main__":
    main()
