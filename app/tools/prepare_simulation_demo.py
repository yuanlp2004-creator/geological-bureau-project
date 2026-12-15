"""Prepare an isolated copy of the multi-element demonstration with matching standards."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import AppConfig
from backend.modules.devices import MethodSignal
from backend.runtime import Runtime
from backend.schemas.methods import MethodSave


def capture_standards(runtime: Runtime, actor: int, method: dict, profile: dict) -> list[int]:
    revision = method["published_version"]
    names = [f"STD-{n:02d}" for n in range(1, 5)]
    lines = [line for line in revision["lines"] if line["enabled"] and line["line_type"] == "analysis"]
    if not lines or any([p["name"] for p in line["standard_points"] if p["active"]] != names for line in lines):
        raise ValueError("演示标准点已变化，请核对原演示包")
    repeats = revision["conditions"]["standard_repeats"]
    queue = runtime.sample_queue_service().create(
        "多元素模拟标准样", [{"pre_name": name, "repeats": repeats} for name in names], actor, name_length=12
    )
    service = runtime.acquisition_service()
    task = None
    sample_ids = []
    for row in queue["items"]:
        selection = {"queue_id": queue["id"], "queue_item_id": row["id"]}
        if task is None:
            task = service.create_task({
                **selection, "name": "多元素模拟标准谱", "task_kind": "sample",
                "device_profile_id": profile["id"], "method_id": method["id"],
                "method_version": revision["version"], "naming_mode": "pre_recorded",
                "anomaly_policy": "stop", "retry_limit": 1,
            }, actor, check_session_number=True)
        else:
            task = service.prepare_queued_sample(task["id"], {
                **selection, "sample_name": row["pre_name"], "repeat_count": row["repeats"],
            }, actor)
        task = service.start(task["id"], actor)
        while task["status"] not in {"stopped", "failed", "paused", "completed"}:
            task = service.step(task["id"], actor)
        if (task["status"] != "completed" or task["sample_kind"] != "standard"
                or task["monitoring"]["state"]["status"] != "normal"
                or len(task["samples"]) != repeats or not all(s["finalized"] for s in task["samples"])):
            raise RuntimeError(f'{row["pre_name"]} 模拟标准谱采集未通过')
        sample_ids.extend(sample["id"] for sample in task["samples"])
    return sample_ids


def prepare(source: Path, output: Path) -> dict:
    """Publish a new data directory only after successful acquisition in staging."""
    source = source.resolve(strict=True)
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"请选择不存在的演示数据目录，保留已有数据 {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        config = AppConfig(data_dir=Path(work) / "data")
        config.ensure_directories()
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(config.database_path)) as copy:
                original.backup(copy)
        runtime = Runtime(config)
        runtime.database.initialize()
        users = runtime.auth_service.list_users()
        actor = next((u["id"] for u in users if u["username"] == "demo" and u["enabled"]), None)
        methods = runtime.methods_service()
        method = next((m for m in methods.list() if m["name"] == "多元素演示方法"), None)
        if (not actor or not method or not method["description"].startswith("脱敏演示数据")
                or method["latest_version"] != 8 or method["current_version"] != 8):
            raise ValueError("仅支持含原始多元素演示方法 v8 的脱敏演示库")
        devices = runtime.devices_service()
        profile = devices.current_profile()
        if not profile or profile["transport"] != "simulator" or any(
            p["enabled"] and p["transport"] != "simulator" for p in devices.profiles()
        ):
            raise ValueError("请使用仅启用模拟设备且当前设备为模拟器的演示库")
        saved = methods.save(method["id"], MethodSave(
            expected_latest_version=method["latest_version"], conditions={"simulation_model": MethodSignal.model},
        ), actor)
        methods.open(method["id"], actor)
        ids = capture_standards(runtime, actor, saved, profile)
        with runtime.database.read() as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("演示库完整性检查未通过")
        config.data_dir.rename(output)
    return {"data_dir": str(output), "version": saved["current_version"], "standard_sample_ids": ids}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="复制脱敏演示库，在副本用 S11 模拟器采集与方法匹配的标准谱")
    parser.add_argument("source", type=Path, help="原演示库 geospectrum.sqlite3")
    parser.add_argument("output", type=Path, help="新演示库目录，不能已存在")
    args = parser.parse_args()
    print(json.dumps(prepare(args.source, args.output), ensure_ascii=False))
