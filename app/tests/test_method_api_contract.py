"""Exercise the method editor's mixed draft/published views at the HTTP boundary."""

import json

from tests.test_methods import _create, _publish, method_client
from tests.test_spectral_lines import _create_line, _line


def test_queue_contract_preserves_empty_selection_and_duplicate_import(method_client):
    client, runtime, headers = method_client
    client.headers.update(headers)
    service = runtime.sample_queue_service()
    path = "/api/v1/sample-queues"
    current = path + "/current"
    assert client.get(current).raise_for_status().json() is None
    queue = client.post(path, json={
        "name": "contract", "name_length": 20, "items": [{"pre_name": "A", "repeats": 2}, {}],
    }).raise_for_status().json()
    assert queue == service.get(queue["id"])
    assert client.put(current, json={"queue_id": queue["id"]}).raise_for_status().json() == queue
    assert client.put(current, json={"queue_id": None}).raise_for_status().json() is None
    data = {"filename": "contract.sam", "content": "S0\t1\n,\t0\n"}
    conflict = client.post(path + "/import", json=data)
    assert conflict.status_code == 409
    detail = conflict.json()["detail"]
    assert detail["code"] == "queue_import_confirmation_required"
    preview = detail["details"]
    assert preview["queue_id"] == queue["id"]
    assert preview["differences"][0]["current"]["name"] == "A"
    assert preview["differences"][0]["incoming"]["name"] == "S0"
    assert service.get(queue["id"]) == queue
    imported = client.post(path + "/import", json={**data, "replace_revision": preview["revision"]}).raise_for_status().json()
    assert imported["id"] == queue["id"] and imported["items"][0]["pre_name"] == "S0"
    assert imported["source_sha256"]
    assert imported == service.get(imported["id"])
    assert client.post(path + "/import", json=data).raise_for_status().json() == imported
    assert client.get(path).raise_for_status().json() == service.list()


def test_method_contract_retains_invalid_draft_and_pinned_version(method_client):
    client, runtime, headers = method_client
    client.headers.update(headers)
    method_id = _create(client, headers)["id"]
    path = f"/api/v1/methods/{method_id}"
    _create_line(client, headers, method_id, _line(254))
    published = _publish(client, headers, method_id)
    client.post(path + "/open").raise_for_status()
    service = runtime.methods_service()
    lines = runtime.spectral_lines_service()

    draft = client.patch(path, json={"conditions": {
        "angle_exposures": [{"angle_deg": "pending", "storage_mode": "unknown", "start_frame": 1, "end_frame": 20}],
        "editor_extension": {"offset": 0, "comment": None},
    }}).raise_for_status().json()
    assert draft["published_version"] == published["published_version"]
    assert draft["version"]["conditions"]["angle_exposures"][0]["angle_deg"] == "pending"
    assert {item["code"] for item in draft["version"]["validation_errors"]} >= {"angle_invalid", "storage_mode_invalid"}
    assert client.post(path + "/publish").status_code == 422

    current = client.get("/api/v1/methods/current").raise_for_status().json()
    assert current["referenced_version"] == published["published_version"]
    assert current["actions"] == service.current()["actions"]
    assert client.get("/api/v1/workspace/state").raise_for_status().json() == current
    assert client.get("/api/v1/methods").raise_for_status().json() == [current["method"]]
    history = client.get(path + "/versions").raise_for_status().json()
    assert history[:2] == [draft["version"], current["referenced_version"]]
    for version, original in zip(history, service.versions(method_id), strict=True):
        for key in ("conditions", "lines", "validation_errors"):
            assert json.dumps(version[key], sort_keys=True) == json.dumps(original[key], sort_keys=True)

    assert client.get("/api/v1/spectral-lines/options").raise_for_status().json() == lines.options()
    assert client.get(path + "/lines").raise_for_status().json() == lines.list(method_id)
    for wavelength in (254, 159):
        response = client.post(path + "/lines/detect", json={"wavelength_nm": wavelength}).raise_for_status()
        assert response.json() == lines.detect(method_id, wavelength, None, 9)
