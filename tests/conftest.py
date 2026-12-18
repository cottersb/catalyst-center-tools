import json
import os
import uuid
from pathlib import Path

# Loader tests pass an explicit path. Do not read a real controllers.env.
os.environ["CATALYST_CONTROLLERS_FILE"] = (
    "/tmp/catalyst-center-tools-pytest-no-controllers"
)
# Menu auto-clean must not inherit a developer .env preference during tests.
os.environ.pop("CLEAN_REPORTS_ALWAYS", None)

import pytest
import requests

import catalyst_endpoints
import catalyst_versions
import config
from audit_helpers import compare_cli, no_sleep, world  # noqa: F401 (shared fixtures)


_REAL_DETECT_VERSION = catalyst_versions.detect_version


@pytest.fixture(autouse=True)
def isolated_version_state(monkeypatch):
    """
    No live release lookup in tests, and no version state shared between them.

    Tests of detection call catalyst_versions.detect_version through
    real_detect_version, with their own HTTP mocks.
    """
    catalyst_versions.clear_detected()
    catalyst_endpoints.reset_preferences()
    monkeypatch.setattr(
        catalyst_versions, "detect_version", lambda controller, token: None
    )
    yield
    catalyst_versions.clear_detected()
    catalyst_endpoints.reset_preferences()


@pytest.fixture(autouse=True)
def isolated_clean_reports_pref(monkeypatch, tmp_path_factory):
    """
    Keep CLEAN_REPORTS_ALWAYS out of the process and away from a real .env.

    Menu start reloads .env for this pref even when controllers.env supplies
    credentials; tests must not pick up a developer file.
    """
    monkeypatch.delenv("CLEAN_REPORTS_ALWAYS", raising=False)
    isolated = tmp_path_factory.mktemp("dot-env-isol") / ".env"
    isolated.write_text("", encoding="utf-8")

    def _path(path=None, *, for_write=False):
        del for_write
        if path is not None:
            return Path(path)
        return isolated

    monkeypatch.setattr(config, "env_file_path", _path)


@pytest.fixture
def real_detect_version():
    """The real catalyst_versions.detect_version, bypassing the autouse stub."""
    return _REAL_DETECT_VERSION


def make_devices(total):
    """Inventory-shaped device records (enough fields for aggregation)."""
    return [
        {
            "id": f"dev-{i}",
            "hostname": f"sw-{i}.example.com",
            "platformId": "C9300-48P",
            "serialNumber": f"FCW{i:08d}",
            "softwareVersion": "17.9.4a",
            "managementIpAddress": f"10.0.{(i // 254) % 255}.{i % 254 or 1}",
        }
        for i in range(1, total + 1)
    ]


class _MockResponse:
    def __init__(self, json_data, status_code=200):
        self._json = json_data
        self.status_code = status_code
        self.text = json.dumps(json_data)

    def json(self):
        return self._json

    def raise_for_status(self):
        if not (200 <= self.status_code < 300):
            raise requests.exceptions.HTTPError(f"Status {self.status_code}")


@pytest.fixture
def make_mock_requests(monkeypatch):
    """
    Install mocks for auth, device list, command-runner, task poll, and file download.

    Usage:
        make_mock_requests(total=1205)
    """

    def _setup(total=1205):
        devices = make_devices(total)
        # task_id -> list of device UUIDs submitted in that batch
        task_devices = {}

        def mock_get(url, headers=None, params=None, verify=True):
            # Task status: complete immediately with a fileId (no multi-second polls)
            if "/task/" in url:
                task_id = url.rstrip("/").split("/")[-1]
                file_id = f"file-for-{task_id}"
                return _MockResponse({
                    "response": {
                        "startTime": 1,
                        "endTime": 2,
                        "progress": json.dumps({"fileId": file_id}),
                        "isError": False,
                        "id": task_id,
                        "serviceType": "Command Runner Service",
                    }
                })

            # File download: one result row per device in that batch
            if "/file/" in url:
                file_id = url.rstrip("/").split("/")[-1]
                task_id = file_id.replace("file-for-", "", 1)
                uuids = task_devices.get(task_id, [])
                body = [
                    {
                        "deviceUuid": device_uuid,
                        "commandResponses": {
                            "SUCCESS": {
                                "show version": f"version output for {device_uuid}",
                                "show inventory": f"inventory output for {device_uuid}",
                            },
                            "BLOCKLISTED": {},
                            "FAILURE": {},
                        },
                    }
                    for device_uuid in uuids
                ]
                return _MockResponse(body)

            # Device inventory pagination (offset is 1-based)
            offset = int((params or {}).get("offset", 1))
            limit = int((params or {}).get("limit", 500))
            start = max(0, offset - 1)
            end = start + limit
            items = devices[start:end]
            return _MockResponse({"response": items})

        def mock_request(method, url, headers=None, data=None, params=None, verify=True):
            if "auth" in url:
                return _MockResponse({"Token": "mock-token", "message": ""})

            if "read-request" in url or "poller" in url or "cli" in url:
                task_id = str(uuid.uuid4())
                try:
                    payload = json.loads(data) if data else {}
                except (TypeError, json.JSONDecodeError):
                    payload = {}
                task_devices[task_id] = payload.get("deviceUuids") or []
                return _MockResponse({
                    "response": {
                        "taskId": task_id,
                        "url": f"/api/v1/task/{task_id}",
                    }
                })

            return _MockResponse({})

        monkeypatch.setattr(requests, "get", mock_get)
        monkeypatch.setattr(requests, "request", mock_request)
        return devices

    return _setup


@pytest.fixture
def make_mock_task_requests(monkeypatch):
    """Mocks for task status and file download APIs (used by task_status tests)."""

    def _setup(
        task_complete=True,
        task_error=False,
        file_id="5150d037-7f72-4f99-82aa-8fd2501dfcca",
    ):
        task_id = str(uuid.uuid4())
        call_count = {"task_calls": 0, "file_calls": 0}

        def mock_get(url, headers=None, params=None, verify=True):
            if "/task/" in url:
                call_count["task_calls"] += 1
                if task_complete and call_count["task_calls"] >= 2:
                    return _MockResponse({
                        "response": {
                            "version": 1767988779488,
                            "startTime": 1767988779488,
                            "endTime": 1767988779608,
                            "progress": json.dumps({"fileId": file_id}),
                            "lastUpdate": 1767988779608,
                            "serviceType": "Command Runner Service",
                            "username": "techm",
                            "isError": task_error,
                            "instanceTenantId": "64c045f6f6c5cb2e249d15a2",
                            "id": task_id,
                        }
                    })
                return _MockResponse({
                    "response": {
                        "version": 1767988779488,
                        "startTime": 1767988779488,
                        "progress": "{}",
                        "serviceType": "Command Runner Service",
                        "username": "techm",
                        "isError": False,
                        "id": task_id,
                    }
                })

            if "/file/" in url:
                call_count["file_calls"] += 1
                return _MockResponse([
                    {
                        "deviceUuid": "7baf60e9-efc2-4f00-bb70-c40dfea2bb2c",
                        "commandResponses": {
                            "SUCCESS": {
                                "show version": "Cisco IOS Software, C9300 Software..."
                            },
                            "BLOCKLISTED": {},
                            "FAILURE": {},
                        },
                    }
                ])

            return _MockResponse({})

        def mock_request(method, url, headers=None, data=None, params=None, verify=True):
            if "auth" in url:
                return _MockResponse({
                    "Token": "mock-token",
                    "message": "",
                })
            return _MockResponse({})

        monkeypatch.setattr(requests, "get", mock_get)
        monkeypatch.setattr(requests, "request", mock_request)

        return {
            "task_id": task_id,
            "file_id": file_id,
            "call_count": call_count,
        }

    return _setup
