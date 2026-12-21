"""Sample number rules and read-only SAM parsing shared by queues and workbooks."""

from __future__ import annotations

from typing import Any

from ..errors import DomainError


OLD_STANDARDS = {f"S{i}": i for i in range(10)} | {f"S{chr(ord('A') + i)}": 10 + i for i in range(6)}


class SampleQueueError(DomainError):
    pass


def normalize_name(value: str, name_length: int = 10, *, normalize_standards: bool = True) -> tuple[str, bool]:
    if name_length not in {10, 12, 20}:
        raise SampleQueueError("sample_name_length_invalid", "样号长度只能选择 12 位或 20 位")
    if any(ord(char) < 32 or 127 <= ord(char) <= 159 or char in '\u2028\u2029' for char in value):
        raise SampleQueueError("sample_name_invalid", "样品名不能包含换行、制表符或其他控制字符")
    value = value.strip()
    if value in {",", ""}:
        return "", False
    upper = value.upper()
    if normalize_standards and upper in OLD_STANDARDS:
        number = OLD_STANDARDS[upper]
        return f"S{number}", True
    if any(char in value for char in "\\/:*?<>|"):
        raise SampleQueueError("sample_name_invalid", "样品名包含不允许的字符")
    try:
        length = len(value.encode("gb18030"))
    except UnicodeEncodeError as exc:
        raise SampleQueueError("sample_name_encoding", "样品名无法按 GB18030 编码") from exc
    if name_length != 10 and len(value) > name_length:
        raise SampleQueueError("sample_name_too_long", f"样号超过 {name_length} 位", details={"limit": name_length})
    if name_length == 10 and length > 10:
        raise SampleQueueError("sample_name_too_long", "样品名超过 10 字节", details={"byte_length": length, "limit": 10})
    return value, False


def _parse_lines(raw: bytes, encoding: str) -> list[dict[str, Any]]:
    try:
        text = raw.decode(encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        raise SampleQueueError('sam_encoding_invalid', '无法读取 SAM 文件编码，请用 GB18030 或 UTF-8 保存后重试') from exc
    records: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("\t", 1)
        if len(parts) != 2:
            errors.append({"line": line_no, "original": line, "reason": "missing_tab"})
            continue
        name_raw, rep_raw = parts
        try:
            name, normalized = normalize_name(name_raw)
            repeats = int(rep_raw.strip() or 0)
            if repeats < 0 or repeats > 10:
                raise ValueError
        except (ValueError, SampleQueueError) as exc:
            reason = exc.code if isinstance(exc, SampleQueueError) else "repeat_invalid"
            errors.append({"line": line_no, "original": line, "reason": reason})
            continue
        records.append(
            {
                "source_name": name_raw.strip(),
                "name": name,
                "normalized_standard": normalized,
                "repeats": repeats,
                "line": line_no,
            }
        )
    if errors:
        raise SampleQueueError("sam_import_invalid", "SAM 导入包含无效行", details={"errors": errors})
    if not records:
        raise SampleQueueError("sam_empty", "SAM 文件中没有可导入的样号记录，原列表已保留", status_code=422)
    if len(records) > 1000:
        raise SampleQueueError("sample_queue_too_large", "样品记录超过 1000 条")
    return records


def _resolve_sam(raw: bytes, encoding: str | None) -> tuple[list[dict[str, Any]], str]:
    if encoding is not None:
        return _parse_lines(raw, encoding), encoding
    if raw.startswith(b'\xef\xbb\xbf'):
        return _parse_lines(raw, 'utf-8-sig'), 'utf-8-sig'
    if raw.isascii():
        return _parse_lines(raw, 'gb18030'), 'gb18030'

    candidates = {}
    errors = []
    for codec in ('gb18030', 'utf-8-sig'):
        try:
            candidates[codec] = _parse_lines(raw, codec)
        except SampleQueueError as exc:
            errors.append(exc)
    if not candidates:
        # Report row validation when either encoding could decode the file.
        raise next((error for error in errors if error.code != 'sam_encoding_invalid'), errors[0])
    if len(candidates) == 1:
        codec, records = next(iter(candidates.items()))
        return records, codec

    legacy, utf8 = candidates['gb18030'], candidates['utf-8-sig']
    if [row['name'] for row in legacy] == [row['name'] for row in utf8]:
        return legacy, 'gb18030'
    legacy_names = {row['line']: row['name'] for row in legacy}
    utf8_names = {row['line']: row['name'] for row in utf8}
    differences = [
        {'line': line, 'gb18030': legacy_names.get(line), 'utf8': utf8_names.get(line)}
        for line in sorted(legacy_names.keys() | utf8_names.keys())
        if legacy_names.get(line) != utf8_names.get(line)
    ]
    raise SampleQueueError(
        'sam_encoding_ambiguous', '两种编码读出的样号不同，请核对后选择',
        details={'differences': differences}, status_code=409,
    )


def read_sample_numbers(raw: bytes, encoding: str | None = None) -> list[dict[str, Any]]:
    records, _ = _resolve_sam(raw, encoding)
    return [{"name": item["name"], "repeats": item["repeats"]} for item in records]


def write_sample_numbers(records: list[dict[str, Any]]) -> bytes:
    for item in records:
        normalize_name(item["name"])
        if not 0 <= item["repeats"] <= 10:
            raise SampleQueueError("repeat_invalid", "SAM 重复次数须在 0 到 10 之间")
    return "".join(f"{item['name']:<8}\t{item['repeats']}\r\n" for item in records).encode("gb18030")
