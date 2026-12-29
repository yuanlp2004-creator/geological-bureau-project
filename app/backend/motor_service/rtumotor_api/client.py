"""Standard-library HTTP client. Motion/configuration requests are never retried."""
import json
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .timing import complete_timing


class MotorApiError(RuntimeError):
    def __init__(self, code, message, *, status_code=None, outcome_uncertain=False, details=None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.outcome_uncertain = outcome_uncertain
        self.details = details


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MotorApiClient:
    def __init__(self, api_key: str, base_url="http://127.0.0.1:8790", timeout_s=90):
        url = urlsplit(base_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("base_url must be an HTTP(S) URL without credentials, query or fragment")
        if not 0 < timeout_s <= 600:
            raise ValueError("timeout_s must be in (0, 600]")
        self.base_url = base_url.rstrip("/") + "/api/v1/motors"
        self.api_key, self.timeout_s = api_key, timeout_s
        self._opener = build_opener(ProxyHandler({}), NoRedirects())

    def _request(self, method, path, payload=None, *, timeout_s=None):
        data = json.dumps(payload, allow_nan=False).encode("utf-8") if payload is not None else None
        headers = {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"}
        request = Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self._opener.open(request, timeout=self.timeout_s if timeout_s is None else timeout_s) as response:
                return json.loads(response.read())
        except HTTPError as exc:
            with exc:
                try:
                    detail = json.loads(exc.read()).get("detail", {})
                except (ValueError, AttributeError, OSError, HTTPException):
                    detail = {}
            code = detail.get("code", "motor_http_error") if isinstance(detail, dict) else "motor_http_error"
            message = detail.get("message", str(detail)) if isinstance(detail, dict) else str(detail)
            raise MotorApiError(code, message, status_code=exc.code, details=detail,
                                outcome_uncertain=method != "GET" and exc.code >= 500) from exc
        except (OSError, URLError, ValueError, HTTPException) as exc:
            raise MotorApiError("motor_http_connection_error", str(exc), outcome_uncertain=method != "GET") from exc

    def ports(self):
        return self._request("GET", "/ports")

    def scan_bluetooth(self):
        return self._request("POST", "/bluetooth/scan")

    def connect(self, profile=None):
        return self._request("POST", "/connect", profile or {"transport": "simulator"})

    def disconnect(self):
        return self._request("POST", "/disconnect")

    def status(self):
        return self._request("GET", "/status")

    def refresh(self):
        return self._request("POST", "/refresh")

    def parameters(self, values=None):
        return self._request("GET" if values is None else "PATCH", "/parameters", values)

    def move(self, angle_deg, correlation_id=""):
        return self._request("POST", "/move", {"angle_deg": angle_deg, "correlation_id": correlation_id})

    def jog(self, delta_deg, correlation_id=""):
        return self._request("POST", "/jog", {"delta_deg": delta_deg, "correlation_id": correlation_id})

    def stop(self):
        return self._request("POST", "/stop")

    def control(self, action):
        if action not in {"enable", "free", "pause", "resume", "restart_flag"}:
            raise ValueError("Unknown control action")
        return self._request("POST", "/control/" + action)

    def set_coordinate(self, angle_deg, reference_note):
        return self._request("POST", "/coordinate", {"angle_deg": angle_deg, "reference_note": reference_note})

    def save_restart(self):
        return self._request("POST", "/save-restart")

    def move_native(self, value: int, unit="pulse", correlation_id=""):
        return self._request("POST", "/move-native", {"unit": unit, "value": str(value), "correlation_id": correlation_id})

    def set_coordinate_native(self, value: int, unit, reference_note):
        return self._request("POST", "/coordinate-native", {"unit": unit, "value": str(value), "reference_note": reference_note})

    def offset_to_zero(self, reference_note):
        return self._request("POST", "/coordinate/offset-to-zero", {"reference_note": reference_note})

    def confirm_home_released(self, release_pulses, reference_note):
        return self._request("POST", "/home/confirm-released",
                             {"release_pulses": release_pulses, "reference_note": reference_note})

    def set_pulse_length(self, pulse_length, reference_note):
        return self._request("PATCH", "/pulse-length", {"pulse_length": pulse_length, "reference_note": reference_note})

    def pause(self):
        return self._request("POST", "/pause")

    def resume(self):
        return self._request("POST", "/resume")

    def read_register(self, name):
        return self._request("GET", "/registers/" + quote(name, safe=""))

    def diagnostics(self):
        return self._request("GET", "/diagnostics")

    def operation(self, operation_id):
        return self._request("GET", "/operations/" + quote(operation_id, safe=""))

    def wait(self, operation_id, timeout_s=60, poll_interval_s=.1):
        if not 0 < timeout_s <= 600 or not .01 <= poll_interval_s <= 5:
            raise ValueError("Invalid polling timing")
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MotorApiError("motor_wait_timeout", "Waiting expired; query the operation or explicitly stop it", outcome_uncertain=True)
            result = self._request("GET", "/operations/" + quote(operation_id, safe=""),
                                   timeout_s=min(remaining, self.timeout_s))
            if time.monotonic() >= deadline:
                raise MotorApiError("motor_wait_timeout", "Waiting expired while receiving the operation; query again or explicitly stop", outcome_uncertain=True)
            operation = result.get("operation") if isinstance(result, dict) else None
            if (not isinstance(operation, dict) or operation.get("id") != operation_id
                    or operation.get("status") not in ("turning", "paused", "completed", "failed", "stopped")
                    or type(result.get("worker_active")) is not bool):
                raise MotorApiError("motor_response_invalid", "Operation response cannot be matched to this request",
                                    outcome_uncertain=True)
            if operation["status"] in {"failed", "stopped"}:
                raise MotorApiError("motor_operation_failed", "Motor operation did not complete", details=operation)
            if operation["status"] == "completed" and not result["worker_active"]:
                if not complete_timing(operation):
                    raise MotorApiError("motor_timing_incomplete", "Incomplete or inconsistent positioning timestamps",
                                        details=operation, outcome_uncertain=True)
                return operation
            time.sleep(min(poll_interval_s, max(0, deadline - time.monotonic())))
