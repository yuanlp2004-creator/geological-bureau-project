"""Calculation profile of a saved method, including pre-profile imports."""

from collections.abc import Mapping
from typing import Any


def calculation_profile(conditions: Mapping[str, Any]) -> str:
    explicit = conditions.get("calculation_profile")
    if explicit in {"legacy_2_0_2", "modern_v1"}:
        return str(explicit)
    return "legacy_2_0_2" if conditions.get("storage_profile") == "legacy_specdirect_202" else "modern_v1"
