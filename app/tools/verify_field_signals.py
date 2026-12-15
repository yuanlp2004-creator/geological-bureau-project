"""Compare twelve 20+3 frame simulator runs with a separate day of field measurements."""
from __future__ import annotations

import json

import numpy as np

from build_field_signals import HOLDOUT, SOURCES, read_series
from backend.modules.devices import AcqSimulatorAdapter, simulate_signal


def generate(count, seconds):
    adapter = AcqSimulatorAdapter()
    adapter.connect({"name": "field comparison", "ccd_indices": list(range(6))}, correlation_id="verification")
    def series(event, phase, frames):
        return [[line["points"] for line in simulate_signal(
            event, sample_kind="normal", phase=phase, frame_index=i, cycle_seconds=seconds
        ).ccds] for i in range(frames)]
    runs = []
    for seed in range(count):
        event = adapter.start_debug(sample="280-288.acq", seed=seed, fault_frame=None, correlation_id="verification")
        runs.append((series(event, "burn", 20), series(event, "dark", 3)))
        adapter.stop_debug(correlation_id="verification")
    adapter.disconnect(correlation_id="verification")
    return [np.asarray(items) for items in zip(*runs)]


def summarize(burn, dark):
    level = burn.mean(axis=(2, 3))
    return {
        "burn_median": float(np.median(burn)),
        "dark_median": float(np.median(dark)),
        "burn_p99": round(float(np.percentile(burn, 99)), 2),
        "clipped_percent": round(100 * float(np.mean(burn == 53247)), 4),
        "median_frame_cv_percent": round(100 * float(np.median(level.std(axis=1) / level.mean(axis=1))), 2),
        "dark_median_by_ccd": np.median(dark, axis=(0, 1, 3)).tolist(),
        "dark_median_abs_change_by_ccd": np.median(np.abs(np.diff(dark.astype(float), axis=1)), axis=(0, 1, 3)).tolist(),
    }


def compare():
    if any(HOLDOUT in entries for entries in SOURCES.values()):
        raise ValueError("Validation data included in templates")
    burn, dark, seconds = read_series(HOLDOUT)
    if (burn.shape, dark.shape, seconds) != ((12, 20, 6, 2048), (12, 3, 6, 2048), 2):
        raise ValueError("Holdout conditions changed")
    simulated = generate(len(burn), seconds)
    field_net = burn.mean(axis=(0, 1)) - dark.mean(axis=(0, 1))
    sim_net = simulated[0].mean(axis=(0, 1)) - simulated[1].mean(axis=(0, 1))
    return {
        "holdout_sha256": HOLDOUT, "runs_each": len(burn), "seconds": seconds, "seeds": [0, len(burn) - 1],
        "field": summarize(burn, dark), "simulated": summarize(*simulated),
        "net_mean_pearson_by_ccd": [round(float(np.corrcoef(x, y)[0, 1]), 4) for x, y in zip(field_net, sim_net)],
        "field_peak_pixels_zero_based": field_net.argmax(axis=1).tolist(),
        "simulated_peak_pixels_zero_based": sim_net.argmax(axis=1).tolist(),
    }


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
