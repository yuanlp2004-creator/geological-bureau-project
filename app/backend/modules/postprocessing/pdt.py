"""Validate the whole SpecDirect matrix, keeping original row indices for Peak/Back."""

from collections import Counter
import struct

from ..methods import pdt_method_payload
from ..spectral_lines import canonical_lines, exposure_interval, method_exposure_mode
from .errors import PostProcessingError


def _key(line, interval):
    # The file stores wavelengths as IEEE Single, even when the method uses decimals.
    try:
        wavelength = struct.pack("<f", float(line["wavelength_nm"]))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise PostProcessingError("postprocessing_pdt_line_mismatch", "谱线缺少有效波长") from exc
    return (line.get("element"), wavelength, interval)


def pdt_layout(payload, method):
    view, restored = pdt_method_payload(method)
    conditions = view.get("conditions", {})
    lines = [line for line in canonical_lines(view.get("lines"), conditions) if line.get("enabled")]
    segmented = method_exposure_mode(conditions, lines) == "line_interval"
    segments = payload.get("exposure_segments") or []
    if segmented != (payload.get("header") == 0x0A73 or bool(segments)):
        raise PostProcessingError("postprocessing_pdt_mode_mismatch", "PDT 区间曝光模式与方法不一致，请核对方法版本")

    # SpecDirect expands each internal line once per distinct interval requested
    # by its analysis lines, including its own interval (TExpSegMap.Build).
    for line in lines:
        interval = exposure_interval(line, conditions) or (1, int(conditions.get("frame_count", 1)))
        line["_exposure_interval"] = list(interval) if segmented else None
    expected = []
    for line in lines:
        intervals = [line["_exposure_interval"]]
        if segmented and line.get("line_type") == "internal_standard":
            for other in lines:
                if (other.get("internal_standard_mode") == "line"
                        and str(other.get("internal_standard_line_id")) == str(line["id"])
                        and other["_exposure_interval"] not in intervals):
                    intervals.append(other["_exposure_interval"])
        expected.extend(_key(line, tuple(pair) if pair else None) for pair in intervals)
    rows = [dict(row) for row in payload.get("lines") or []]
    if len(rows) != len(expected) or (segmented and len(segments) != len(rows)):
        raise PostProcessingError("postprocessing_pdt_line_count_mismatch",
                                  f"PDT 有 {len(rows)} 行，方法展开后有 {len(expected)} 行，请核对内标及区间曝光")
    actual = []
    for index, row in enumerate(rows):
        interval = (segments[index]["left"], segments[index]["right"]) if segmented else None
        row["_exposure_interval"] = list(interval) if interval else None
        actual.append(_key(row, interval))
    # Legacy MTD display order is not necessarily the wavelength order of the
    # file. Reject even a single unmatched or ambiguous row, including auxiliaries.
    if len(set(actual)) != len(actual):
        raise PostProcessingError("postprocessing_pdt_line_mismatch",
                                  "PDT 有相同元素、波长及曝光区间的重复谱线，无法唯一对应")
    missing = Counter(expected) - Counter(actual)
    if missing:
        element, wave, interval = next(iter(missing))
        label = f"{element} {struct.unpack('<f', wave)[0]:.4f} nm"
        if interval:
            label += f"（第 {interval[0]}–{interval[1]} 帧）"
        raise PostProcessingError("postprocessing_pdt_line_mismatch", f"PDT 无法匹配方法谱线 {label}，请核对方法版本")
    positions = {key: index for index, key in enumerate(actual)}
    return lines, rows, {"exposure_restored": restored, "source_indices": [positions[key] for key in expected]}


def pdt_targets(payload, imported):
    """Only relax a historical single-target guess for evidenced same-key imports."""
    target = payload.get("method_target_id")
    if target is not None and int(target) not in imported:
        return (int(target),)
    return imported


def pdt_candidates(payload, versions, imported=()):
    targets = pdt_targets(payload, imported)
    legacy = payload.get("method_legacy_id")
    compatible = []
    issue = "没有与 PDT 对应的已发布方法，请先核对旧方法库"
    for version in versions:
        if targets and version.method.id not in targets:
            continue
        if legacy is not None and str(version.payload.get("legacy_migration", {}).get("legacy_method_id")) != str(legacy):
            continue
        if not targets and legacy is None:
            continue
        try:
            pdt_layout(payload, version.payload)
        except PostProcessingError as exc:
            if not compatible:
                issue = exc.message
            continue
        compatible.append(version.version_id)
    return {"pdt_versions": compatible, **({} if compatible else {"pdt_issue": issue})}
