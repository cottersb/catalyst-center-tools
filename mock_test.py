"""
Mock test to simulate Catalyst Center API responses with more than 500 devices.

Exercises the full pipeline: inventory → command batches → task wait → file
download → aggregate → export (Excel or CSV).

Run locally:
    python mock_test.py
    # or: .venv/bin/python mock_test.py
"""

import json
import os
import uuid

# This smoke test stays on the single .env controller.
os.environ["CATALYST_CONTROLLERS_FILE"] = (
    "/tmp/catalyst-center-tools-mock-test-no-controllers"
)

import requests

from run_commands import main

TOTAL_DEVICES = 1205

_mock_devices = [
    {
        "id": f"dev-{i}",
        "hostname": f"sw-{i}.example.com",
        "platformId": "C9300-48P",
        "serialNumber": f"FCW{i:08d}",
        "softwareVersion": "17.9.4a",
        "managementIpAddress": f"10.0.{(i // 254) % 255}.{i % 254 or 1}",
    }
    for i in range(1, TOTAL_DEVICES + 1)
]

# task_id -> device UUIDs for that command-runner batch
_task_devices = {}


class MockResponse:
    def __init__(self, json_data, status_code=200):
        self._json = json_data
        self.status_code = status_code
        self.text = json.dumps(json_data)

    def json(self):
        return self._json

    def raise_for_status(self):
        if not (200 <= self.status_code < 300):
            raise requests.exceptions.HTTPError(f"Status {self.status_code}")


def mock_get(url, headers=None, params=None, verify=True):
    if "/task/" in url:
        task_id = url.rstrip("/").split("/")[-1]
        file_id = f"file-for-{task_id}"
        return MockResponse({
            "response": {
                "startTime": 1,
                "endTime": 2,
                "progress": json.dumps({"fileId": file_id}),
                "isError": False,
                "id": task_id,
            }
        })

    if "/file/" in url:
        file_id = url.rstrip("/").split("/")[-1]
        task_id = file_id.replace("file-for-", "", 1)
        uuids = _task_devices.get(task_id, [])
        return MockResponse([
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
        ])

    offset = int((params or {}).get("offset", 1))
    limit = int((params or {}).get("limit", 500))
    start = max(0, offset - 1)
    end = start + limit
    return MockResponse({"response": _mock_devices[start:end]})


def mock_request(method, url, headers=None, data=None, params=None, verify=True):
    if "auth" in url:
        return MockResponse({"Token": "mock-token"})

    if "read-request" in url or "poller" in url or "cli" in url:
        task_id = str(uuid.uuid4())
        try:
            payload = json.loads(data) if data else {}
        except (TypeError, json.JSONDecodeError):
            payload = {}
        _task_devices[task_id] = payload.get("deviceUuids") or []
        return MockResponse({
            "response": {
                "taskId": task_id,
                "url": f"/api/v1/task/{task_id}",
            }
        })

    return MockResponse({})


requests.get = mock_get
requests.request = mock_request


if __name__ == "__main__":
    exit(main())
