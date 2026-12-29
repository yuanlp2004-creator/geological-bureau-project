"""Exercise the independent motor API with its packaged simulator only."""
import json
import secrets
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.motor_service.rtumotor_api.application import create_app


def test_standalone_motor_session(tmp_path):
    root = Path(__file__).resolve().parents[1] / "backend" / "motor_service"
    profile = json.loads((root / "examples" / "simulator.json").read_bytes())
    assert profile["transport"] == "simulator"
    debug_key, capture_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    app = create_app(api_key=debug_key, acquisition_key=capture_key, runtime_dir=tmp_path)
    debug = {"Authorization": f"Bearer {debug_key}"}
    capture = {"Authorization": f"Bearer {capture_key}"}
    api = "/api/v1/motors"
    with TestClient(app) as client:
        assert client.get("/health").json()["ready"] is True
        assert client.get("/motor-debug/").status_code == 200
        assert client.get(f"{api}/status").status_code == 401
        assert client.get(f"{api}/status", headers=debug).json()["state"] == "disconnected"
        assert client.post(f"{api}/connect", headers=debug, json=profile).json()["simulated"] is True
        lease = client.post(f"{api}/capture/acquire", headers=capture, json={"owner": "offline-test"}).json()
        owner = {**capture, "X-Motor-Lease": lease["lease_token"]}
        assert client.post(f"{api}/move", headers=debug, json={"angle_deg": 45}).status_code == 409
        move = client.post(f"{api}/move", headers=owner, json={"angle_deg": 45})
        assert move.status_code == 202
        operation_id = move.json()["operation"]["id"]
        deadline = time.monotonic() + 4
        while True:
            result = client.get(f"{api}/operations/{operation_id}", headers=owner).json()
            if not result["worker_active"]:
                break
            assert time.monotonic() < deadline, "Simulator did not settle"
            time.sleep(0.05)
        assert result["operation"]["status"] == "completed"
        assert result["operation"]["quantized_angle_deg"] == 45
        assert client.post(f"{api}/stop", headers=owner).json()["stop_confirmed"] is True
        assert client.post(f"{api}/capture/release", headers=owner).json()["capture_control"] is None
        assert client.post(f"{api}/move", headers=owner, json={"angle_deg": 0}).status_code == 409
        assert client.post(f"{api}/disconnect", headers=debug).json()["state"] == "disconnected"
