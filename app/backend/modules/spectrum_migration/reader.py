from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from ...resources.legacy_reader import spectrum_reader
from ..legacy_migration import LegacyAccessReader, LegacyMigrationError

# For smaller files a second Jet startup would cost about as much as
# completing the import and would briefly flash the preview.
PREVIEW_MIN_BYTES = 32 * 1024 * 1024
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _invalid(message: str, **details: Any) -> LegacyMigrationError:
    return LegacyMigrationError("legacy_reader_output_invalid", message, details=details)


def _output_file(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if path.parent != root or not path.is_file():
        raise _invalid("旧谱分块读取器输出文件无效")
    return path


def _read_tables(output: Path, manifest: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Validate the complete row directory before consuming individual fields."""
    root = output.resolve()
    counts = manifest.get("table_counts")
    if not isinstance(counts, dict) or not all(
        name and type(count) is int and count >= 0 for name, count in counts.items()
    ):
        raise _invalid("旧谱分块读取器表清单无效")
    # Preserve the distinction between an empty table and a missing one.
    tables: dict[str, list[dict[str, Any]]] = {name: [] for name in counts}
    packed = manifest["format_version"] == 3
    data = _output_file(root, "blobs.bin") if packed else None
    size = data.stat().st_size if data else 0
    offset = 0
    rows = _output_file(root, str(manifest.get("rows_file", "")))
    with rows.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise _invalid("旧谱分块读取器行清单无效", line=line_number) from exc
            if not isinstance(record, dict):
                raise _invalid("旧谱分块读取器行清单无效", line=line_number)
            table = record.get("table")
            values = record.get("values")
            if (not isinstance(table, str) or table not in tables or not isinstance(values, dict)
                    or record.get("row_index") != len(tables[table])):
                raise _invalid("旧谱分块读取器行清单字段或顺序无效", line=line_number)
            for value in values.values():
                if not isinstance(value, dict) or value.get("kind") == "number":
                    continue
                if packed:
                    length = value.get("byte_length")
                    if (value.get("kind") != "blob_slice" or type(value.get("offset")) is not int
                            or value["offset"] != offset or type(length) is not int or not 0 <= length <= size - offset):
                        raise _invalid("旧谱数据分段越界、重叠或不连续", line=line_number)
                    value["path"] = str(data)
                    offset += length
                elif value.get("kind") == "blob_file":
                    value["path"] = str(_output_file(root, str(value.get("file", ""))))
                else:
                    raise _invalid("旧谱分块读取器 BLOB 类型无效", line=line_number)
            tables[table].append(values)
    if offset != size or any(len(tables[name]) != count for name, count in counts.items()):
        raise _invalid("旧谱数据长度或记录数与清单不一致")
    return tables


def _manifest(stdout: str, *, packed: bool) -> dict[str, Any]:
    try:
        manifest = json.loads(stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise _invalid("旧谱读取器返回了无效 JSON") from exc
    if not isinstance(manifest, dict) or manifest.get("format_version") != (3 if packed else 2):
        raise LegacyMigrationError("legacy_reader_version_invalid", "旧谱分块读取器输出版本不兼容")
    if packed and (manifest.get("process_bits") != 32 or manifest.get("mode") != "Read"
                   or manifest.get("provider") != "Microsoft.Jet.OLEDB.4.0"):
        raise _invalid("旧谱读取器的位数、提供程序或只读模式无效")
    return manifest


def _first_band(helper: Path, copied: Path, receive: Callable[[dict], None]) -> None:
    """Read just the layout and the first band of the same private copy."""
    try:
        with tempfile.TemporaryDirectory(dir=copied.parent) as directory:
            result = subprocess.run(
                [str(helper), str(copied), directory, "--first"],
                capture_output=True, text=True, encoding="utf-8", timeout=10, check=True, creationflags=_NO_WINDOW,
            )
            tables = _read_tables(Path(directory), _manifest(result.stdout, packed=True))
            receive({"tables": tables})
    except (LegacyMigrationError, OSError, subprocess.SubprocessError):
        # Optional preview. The normal reader still checks the complete file
        # and supplies the authoritative error if the input is malformed.
        logging.getLogger(__name__).info("CMT first-band preview unavailable")


class SpectrumAccessReader:
    def read(
        self, source: Path, before: dict[str, Any], *, preview: Callable[[dict], None] | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        bundle = Path(tempfile.mkdtemp(prefix="geospectrum-s08-"))
        try:
            output = bundle / "reader-output"
            output.mkdir()
            copied = bundle / ("source" + source.suffix)
            timeout = max(120, min(540, int(before["size"] / (1024 * 1024) * 1.5) + 120))
            legacy = LegacyAccessReader()
            helper = spectrum_reader(bundle)
            if helper:
                # Opening the copy successfully proves the provider is available.
                # Probe separately only on failure, retaining actionable diagnostics.
                name = "jet-x86-spectrum"
                command = [str(helper), str(copied), str(output)]
                diagnostic = None
            else:
                diagnostic = legacy.diagnostics()
                if not diagnostic["available"]:
                    raise LegacyMigrationError(
                        "legacy_reader_unavailable", diagnostic["message"], status_code=503, details=diagnostic
                    )
                candidate = legacy.streaming_command()
                if candidate is None:
                    raise LegacyMigrationError(
                        "spectrum_streaming_reader_unavailable", "未找到支持分块 BLOB 输出的 32 位 Jet 读取器",
                        status_code=503, details=diagnostic,
                    )
                name, prefix = candidate
                command = [*prefix, "-Path", str(copied), "-OutputDirectory", str(output)]
            shutil.copy2(source, copied)
            early = helper and preview and source.suffix.lower() == ".cmt" and before["size"] >= PREVIEW_MIN_BYTES
            try:
                # Both Jet processes open the same private copy read-only and
                # write into separate directories. Join before bundle cleanup.
                with (ThreadPoolExecutor(max_workers=1) if early else nullcontext()) as pool:
                    pending = pool.submit(_first_band, helper, copied, preview) if pool else None
                    result = subprocess.run(
                        command, capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=False,
                        creationflags=_NO_WINDOW,
                    )
                    if pending:
                        pending.result()
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise LegacyMigrationError(
                    "legacy_reader_failed", "旧谱读取器执行失败", status_code=503, details={"reason": str(exc)}
                ) from exc
            if result.returncode != 0:
                diagnostic = diagnostic or legacy.diagnostics()
                if not diagnostic["available"]:
                    raise LegacyMigrationError(
                        "legacy_reader_unavailable", diagnostic["message"], status_code=503, details=diagnostic
                    )
                raise LegacyMigrationError(
                    "legacy_reader_failed", "Jet 无法分块读取旧谱文件临时副本",
                    details={"exit_code": result.returncode, "stderr": result.stderr.strip()[-1000:]},
                )
            manifest = _manifest(result.stdout, packed=bool(helper))
            if helper:
                diagnostic = {
                    "available": True, "code": "legacy_reader_ready", "message": "32 位 Jet 4.0 旧谱读取器可用",
                    "provider": manifest["provider"], "process_bits": 32,
                    "attempts": [{"reader": name, "available": True, "provider": manifest["provider"], "process_bits": 32}],
                }
            payload = {
                "format_version": manifest["format_version"], "provider": manifest.get("provider"),
                "mode": manifest.get("mode"), "file": source.name, "tables": _read_tables(output, manifest),
                "_streaming_bundle": str(bundle),
            }
            if helper:
                payload["_blob_pack"] = str((output / "blobs.bin").resolve())
            return payload, {
                **diagnostic, "reader": name, "streaming_blobs": True, "timeout_seconds": timeout,
            }
        except Exception:
            shutil.rmtree(bundle, ignore_errors=True)
            raise
