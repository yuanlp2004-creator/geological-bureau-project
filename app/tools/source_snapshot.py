"""Copy and verify current app/ sources and the read-only simulator build inputs.

Run from app/ with no arguments for a temporary rehearsal. --output creates
a new delivery folder with source-manifest.json. --check compares it with the
working tree. --verify checks a received copy without requiring Git. Only use
--with-test-samples for a local full regression with historical reference data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "source-manifest.json"
BUILD_INPUTS = {f"Spec Source/Res/模拟数据/{name}.acq" for name in ("280-288", "291-299", "303-310")}
TEST_SAMPLES = {
    "Spec Source/Bin/DIRECT.MTD", "Spec Source/Bin/DIRECT.CFG", "Spec Source/Bin/DIRECT.OPT",
    "Spec Source/Bin/DATA/测试15-5_20170509_[2-16].cmt",
    "Spec Source/Bin/DATA/测试15-5_20190421_1842.dat", "Spec Source/Bin/DATA/测试15-5_20190421_1842.pdt",
    "Spec Source/Bin/DATA/测试15-5_20260529_0805.dat", "Spec Source/Bin/DATA/测试15-5_20260529_0805.pdt",
    "Spec Source/Bin/DATA/AgBSn最大值-20S_20261203_0041.cdt",
    "Spec Source/Bin/DATA/生产用方法_20170526_1135.cmt", "Spec Source/Bin/DATA/测试15-5_20260531_1755.pdt",
    "docs/acceptance-reports/README.md",
    "docs/acceptance-reports/S00/baseline/golden/legacy-gaussian.json",
    "docs/acceptance-reports/S00/baseline/golden/legacy-signal-processing.json",
    "docs/acceptance-reports/S00/baseline/golden/legacy-curve-fit.json",
}
# This UI component contains form logic, not stored credentials.
RESET_DIALOG = "app/frontend/src/pages/auth/ResetPasswordDialog.tsx"
REQUIRED = {
    RESET_DIALOG,
    "app/backend/main.py", "app/backend/desktop_login.py", "app/tests/test_desktop_login.py",
    "app/frontend/src/pages/auth/rolePermissions.ts", "app/frontend/tests/rolePermissions.test.mjs",
    "app/requirements.txt", "app/backend/requirements.txt", "app/frontend/pnpm-lock.yaml",
    "app/package-lock.json", "app/src-tauri/Cargo.lock", "app/tools/source_snapshot.py",
} | BUILD_INPUTS
EXCLUDED = {
    ".local", ".git", ".venv", "venv", "node_modules", "dist", "target", "bin", "obj", "binaries",
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "data", "logs", "tmp", "backups",
}
SOURCE_TYPES = {
    ".py", ".ts", ".tsx", ".mjs", ".mts", ".js", ".jsx", ".css", ".html", ".rs", ".cs", ".csproj",
    ".ps1", ".toml", ".json", ".yaml", ".yml", ".ini", ".lock", ".md", ".txt", ".png", ".svg", ".ico",
}


def _included(name: str) -> bool:
    if name in BUILD_INPUTS or name in TEST_SAMPLES:
        return True
    path = Path(name)
    if not name.startswith("app/") or any(part.startswith(".") or part.lower() in EXCLUDED for part in path.parts[:-1]):
        return False
    if name in {"app/.gitignore", RESET_DIALOG}:
        return True
    lower = path.name.lower()
    if lower.startswith((".", "~", "tmp_", "tmp-")) or any(token in lower for token in (
        "credential", "secret", "password", "private_key", "private-key", "api_key", "api-key", "token.", ".tmp.", ".bak.",
    )):
        return False
    if name.startswith("app/backend/resources/simulator/") and (lower.endswith(".acq") or lower == "field-signals.zip"):
        return True
    if name.startswith("app/tests/fixtures/legacy_runtime/") and lower in {"direct.mtd", "direct.cfg", "direct.opt"}:
        return True
    return path.suffix.lower() in SOURCE_TYPES


def working_files(root: Path, *, with_test_samples: bool = False) -> list[str]:
    # Use Git for membership only. Read working bytes, never the index or HEAD.
    raw = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "app"], cwd=root,
    )
    names = set(raw.decode("utf-8").split("\0")) - {""}
    names.update(BUILD_INPUTS)
    if with_test_samples:
        names.update(TEST_SAMPLES)
    return sorted(name for name in names if _included(name) and (root / name).is_file()
                  and (root / name).resolve() == root / name)


def _records(root: Path, names: list[str]) -> dict:
    if missing := REQUIRED.difference(names):
        raise ValueError(f"Missing required source: {sorted(missing)}")
    records = {}
    for name in names:
        path = root / name
        if not _included(name) or path.resolve(strict=True) != path:
            raise ValueError(f"Unexpected source file or link: {name}")
        with path.open("rb") as stream:
            records[name] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    return records


def verify(folder: Path, *, against: Path | None = None) -> dict:
    index = folder / MANIFEST
    if index.resolve(strict=True) != index:
        raise ValueError("The source manifest cannot be a link")
    raw = index.read_bytes()
    manifest = json.loads(raw)
    if manifest.get("schema_version") != 1 or not isinstance(manifest.get("files"), dict):
        raise ValueError("Invalid source manifest")
    expected = manifest["files"]
    include_samples = manifest.get("with_test_samples", False)
    if type(include_samples) is not bool or expected.keys() & TEST_SAMPLES != (TEST_SAMPLES if include_samples else set()):
        raise ValueError("Unexpected or incomplete legacy test inputs")
    names = []
    for directory, dirs, files in os.walk(folder, followlinks=False):
        for entry in dirs:
            path = Path(directory) / entry
            if path.resolve(strict=True) != path:
                raise ValueError(f"Unexpected directory link: {path}")
        for entry in files:
            name = (Path(directory) / entry).relative_to(folder).as_posix()
            if name != MANIFEST:
                names.append(name)
    actual = _records(folder, sorted(names))
    def compare(label, records):
        if records != expected:
            changed = sorted(name for name in records.keys() | expected.keys() if records.get(name) != expected.get(name))
            raise ValueError(f"{label} differs from source manifest: {changed[:10]}")

    compare("snapshot", actual)
    if against is not None:
        compare("working tree", _records(against, working_files(against, with_test_samples=include_samples)))
    return {"file_count": len(actual), "bytes": sum(item["bytes"] for item in actual.values()),
            "manifest_sha256": hashlib.sha256(raw).hexdigest()}


def create(root: Path, output: Path, *, with_test_samples: bool = False) -> dict:
    if output.exists() or output.is_relative_to(root) and not output.is_relative_to(root / "app/.local"):
        raise ValueError("Choose a new folder outside the project or under app/.local/")
    output.parent.mkdir(parents=True, exist_ok=True)
    names = working_files(root, with_test_samples=with_test_samples)
    with tempfile.TemporaryDirectory(prefix=".source-", dir=output.parent) as temporary:
        stage = Path(temporary) / "snapshot"
        for name in names:
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, target)
        payload = {"schema_version": 1, "with_test_samples": with_test_samples, "files": _records(root, names)}
        (stage / MANIFEST).write_bytes(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
        result = verify(stage, against=root)
        stage.rename(output)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="create and check a new snapshot")
    mode.add_argument("--check", type=Path, help="verify a snapshot against this working tree")
    mode.add_argument("--verify", type=Path, help="verify a received snapshot using its manifest only")
    parser.add_argument("--with-test-samples", action="store_true", help="include local legacy test inputs")
    args = parser.parse_args()
    if args.with_test_samples and (args.verify or args.check):
        parser.error("--with-test-samples is a creation option")
    if args.output:
        result = create(ROOT, args.output.resolve(), with_test_samples=args.with_test_samples)
    elif args.verify or args.check:
        result = verify((args.verify or args.check).resolve(), against=ROOT if args.check else None)
    else:
        with tempfile.TemporaryDirectory(prefix="geospectrum-source-") as temp:
            result = create(ROOT, Path(temp).resolve() / "snapshot", with_test_samples=args.with_test_samples)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
