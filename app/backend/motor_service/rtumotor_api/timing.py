"""Host-side motion evidence. No assumptions about the CCD exposure clock."""
import math


def _seconds(value):
    return type(value) in (int, float) and 0 <= value < 1e20 and math.isfinite(value)


def complete_timing(operation):
    """Check all legs, including an intermediate zero. Never infer a missing time."""
    stamps = operation.get("waypoint_timing")
    points = operation.get("waypoints")
    count = operation.get("waypoint_count")
    if (type(count) is not int or count < 1 or not isinstance(stamps, list)
            or not isinstance(points, list) or len(stamps) != count or len(points) != count
            or operation.get("waypoint_index") != count - 1
            or not _seconds(operation.get("started_at")) or not _seconds(operation.get("completed_at"))):
        return False
    # Older servers provide the per-leg monotonic times but no request timestamp.
    previous = operation.get("request_received_monotonic_s", 0)
    if not _seconds(previous):
        return False
    for index, stamp in enumerate(stamps):
        if not isinstance(stamp, dict) or stamp.get("index") != index:
            return False
        for field in ("command_requested", "command_acknowledged", "target_reached_observed", "settled"):
            observed = stamp.get(field + "_monotonic_s")
            if not _seconds(stamp.get(field + "_at")) or not _seconds(observed) or observed < previous:
                return False
            previous = observed
    last = stamps[-1]
    if not isinstance(last.get("target_mms"), str) or last["target_mms"] != operation.get("target_mms"):
        return False
    if "timing_complete" in operation or "request_received_monotonic_s" in operation:
        return (operation.get("timing_complete") is True
                and _seconds(operation.get("request_received_at"))
                and "request_received_monotonic_s" in operation
                and operation.get("final_settled_at") == last["settled_at"]
                and operation.get("final_settled_monotonic_s") == previous
                and operation.get("request_to_settled_s") == previous - operation["request_received_monotonic_s"]
                and operation.get("first_command_to_settled_s") == previous - stamps[0]["command_requested_monotonic_s"])
    return True
