"""
Version detection, endpoint selection and fallback.

The simulated controllers below serve only the path sets listed for each
release. They model published endpoint availability, not captured traffic.
"""

import json

import pytest
import requests

import catalyst_endpoints
import catalyst_versions
import config
from audit_helpers import Reply, controller_for
from catalyst_endpoints import EndpointUnavailable, call_variants, endpoint_url, paginate
from catalyst_versions import (
    ApiVersion,
    compare,
    nearest_release,
    normalize_override,
    parse_version,
    version_from_payload,
)
from config import Controller, ControllerConfigError, controllers_from_text
from devices import get_all_devices, resync_devices
from sites import (
    build_update_payload,
    extract_task_id,
    get_buildings,
    update_building,
)
from task_status import (
    download_task_results,
    extract_file_id,
    get_task_by_id,
    wait_for_task,
)

# Milestones plus one identical 2.3.7.x patch (inherits min-version paths).
RELEASES = ["2.3.7.9", "2.3.7.11", "3.1.6", "3.2.3"]
MILESTONES = ["2.3.7.9", "3.1.6", "3.2.3"]
TOKEN = "tok"


class FakeController:
    """
    Routes requests.get / put / request to handlers by path prefix.

    Anything not registered answers 404, which is how a controller answers a
    path its release does not serve.
    """

    def __init__(self, monkeypatch):
        self.routes = {}
        self.calls = []
        monkeypatch.setattr(requests, "get", lambda url, **kw: self.handle("GET", url, **kw))
        monkeypatch.setattr(requests, "put", lambda url, **kw: self.handle("PUT", url, **kw))
        monkeypatch.setattr(
            requests, "request", lambda method, url, **kw: self.handle(method, url, **kw)
        )

    def serve(self, method, path_prefix, reply):
        self.routes[(method, path_prefix)] = reply

    def paths(self):
        return [path for _method, path in self.calls]

    def handle(self, method, url, **kwargs):
        path = url.split(".test", 1)[-1].replace(":443", "")
        self.calls.append((method, path))
        best = None
        for (m, prefix), reply in self.routes.items():
            if m == method and path.startswith(prefix):
                if best is None or len(prefix) > len(best[0]):
                    best = (prefix, reply)
        if best is None:
            return Reply({"message": "not found"}, 404)
        reply = best[1]
        return reply(path, kwargs) if callable(reply) else reply


@pytest.fixture
def fake(monkeypatch):
    return FakeController(monkeypatch)


def done_task(task_id, progress=None):
    return Reply({
        "response": {
            "id": task_id,
            "startTime": 1,
            "endTime": 2,
            "isError": False,
            "progress": progress if progress is not None else json.dumps({"fileId": "f-1"}),
        }
    })


# --- version parsing -------------------------------------------------------


@pytest.mark.parametrize("text,expected", [
    ("2.3.7.9", (2, 3, 7, 9)),
    ("2.3.7.9-70123", (2, 3, 7, 9)),
    ("3.1.6", (3, 1, 6)),
    ("3.2.3-75012", (3, 2, 3)),
    ("v3.1.6", (3, 1, 6)),
    ("garbage", None),
    ("", None),
    (None, None),
])
def test_parse_version(text, expected):
    assert parse_version(text) == expected


def test_compare_pads_short_versions():
    assert compare((3, 1), (3, 1, 0)) == 0
    assert compare((2, 3, 7, 11), (2, 3, 7, 9)) == 1
    assert compare((2, 3, 7, 11), (3, 0)) == -1


@pytest.mark.parametrize("number,release", [
    ((2, 3, 7, 9), "2.3.7.9"),
    ((2, 3, 7, 10), "2.3.7.9"),
    ((2, 3, 7, 11), "2.3.7.9"),  # identical patch; no separate milestone
    ((3, 1, 3), "2.3.7.9"),
    ((3, 1, 6), "3.1.6"),
    ((3, 1, 7), "3.1.6"),
    ((3, 2, 3), "3.2.3"),
    ((3, 2, 9), "3.2.3"),
    ((2, 3, 5, 0), "2.3.7.9"),
])
def test_nearest_release(number, release):
    assert nearest_release(number) == release


def test_api_version_tested_flag():
    assert ApiVersion((2, 3, 7, 9)).tested
    assert ApiVersion((2, 3, 7, 11)).tested
    assert ApiVersion((3, 1, 3)).tested  # above the floor, even if not a milestone
    assert ApiVersion((3, 1, 6)).tested
    assert not ApiVersion((2, 3, 7, 8)).tested
    assert not ApiVersion((2, 3, 5, 0)).tested


@pytest.mark.parametrize("value,expected", [
    ("", ""),
    (None, ""),
    ("auto", ""),
    ("AUTO", ""),
    ("3.1.6", "3.1.6"),
    (" 2.3.7.11 ", "2.3.7.11"),
])
def test_normalize_override(value, expected):
    assert normalize_override(value) == expected


@pytest.mark.parametrize("value", ["3", "3.1", "latest", "3.1.6-beta", "x.y.z"])
def test_normalize_override_rejects(value):
    with pytest.raises(ValueError):
        normalize_override(value)


@pytest.mark.parametrize("body,expected", [
    ({"response": {"installedVersion": "2.3.7.9-70123"}, "version": "1.0"}, (2, 3, 7, 9)),
    ({"response": {"installedVersion": "3.1.6-75001"}}, (3, 1, 6)),
    ({"response": [{"installedVersion": "3.2.3-1"}]}, (3, 2, 3)),
    ({"response": {"version": "3.1.6"}}, (3, 1, 6)),
    ({"response": {}, "version": "1.0"}, None),
    ({"version": "1.0"}, None),
    ("text", None),
])
def test_version_from_payload(body, expected):
    assert version_from_payload(body) == expected


# --- detection -------------------------------------------------------------


@pytest.mark.parametrize("release,reported", [
    ("2.3.7.9", "2.3.7.9-70123"),
    ("2.3.7.11", "2.3.7.11-70456"),
    ("3.1.6", "3.1.6-75021"),
    ("3.2.3", "3.2.3-76010"),
])
def test_detect_version_per_release(fake, real_detect_version, release, reported, capsys):
    fake.serve("GET", "/dna/intent/api/v1/dnac-release", Reply({
        "response": {"installedVersion": reported}, "version": "1.0",
    }))
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    version = real_detect_version(controller, TOKEN)
    assert version.text == release
    assert version.source == "detected"
    assert version.tested
    assert controller.version.text == release
    assert f"API version {release} (detected)" in capsys.readouterr().out


def test_detect_version_uses_second_path_when_first_is_missing(fake, real_detect_version):
    fake.serve("GET", "/dna/system/api/v1/releases/releaseSummary", Reply({
        "response": {"installedVersion": "3.1.6-1"},
    }))
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    assert real_detect_version(controller, TOKEN).text == "3.1.6"
    assert fake.paths() == [
        "/dna/intent/api/v1/dnac-release",
        "/dna/system/api/v1/releases/releaseSummary",
    ]


def test_detect_version_is_cached_per_host(fake, real_detect_version):
    fake.serve("GET", "/dna/intent/api/v1/dnac-release", Reply({
        "response": {"installedVersion": "3.2.3-1"},
    }))
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    real_detect_version(controller, TOKEN)
    real_detect_version(controller, TOKEN)
    assert len(fake.calls) == 1


def test_detect_version_failure_keeps_baseline_and_warns_once(fake, real_detect_version, capsys):
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    first = real_detect_version(controller, TOKEN)
    real_detect_version(controller, TOKEN)
    assert first.source == "default"
    assert first.text == catalyst_versions.BASELINE_RELEASE
    out = capsys.readouterr().out
    assert out.count("could not read the release") == 1
    assert "CATALYST_API_VERSION" in out


def test_detect_version_survives_request_errors(monkeypatch, real_detect_version):
    def boom(url, **kwargs):
        raise requests.exceptions.ConnectionError("down")

    monkeypatch.setattr(requests, "get", boom)
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    assert real_detect_version(controller, TOKEN).source == "default"


def test_override_skips_the_lookup(fake, real_detect_version):
    controller = controller_for("3.1.6")
    version = real_detect_version(controller, TOKEN)
    assert version.text == "3.1.6"
    assert version.source == "override"
    assert fake.calls == []


def test_release_below_minimum_warns_once(fake, real_detect_version, capsys):
    fake.serve("GET", "/dna/intent/api/v1/dnac-release", Reply({
        "response": {"installedVersion": "2.3.5.0-1"},
    }))
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    real_detect_version(controller, TOKEN)
    out = capsys.readouterr().out
    assert "below the minimum supported release" in out
    assert "2.3.7.9" in out


def test_patch_above_minimum_does_not_warn(fake, real_detect_version, capsys):
    fake.serve("GET", "/dna/intent/api/v1/dnac-release", Reply({
        "response": {"installedVersion": "3.1.3-1"},
    }))
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    version = real_detect_version(controller, TOKEN)
    assert version.tested
    assert "below the minimum supported release" not in capsys.readouterr().out


def test_get_token_runs_detection(monkeypatch, fake, real_detect_version):
    import auth

    monkeypatch.setattr(catalyst_versions, "detect_version", real_detect_version)
    fake.serve("POST", "/dna/system/api/v1/auth/token", Reply({"Token": "abc"}))
    fake.serve("GET", "/dna/intent/api/v1/dnac-release", Reply({
        "response": {"installedVersion": "3.2.3-1"},
    }))
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    assert auth.get_token(controller) == "abc"
    assert controller.version.text == "3.2.3"


def test_get_token_accepts_lowercase_key(fake):
    import auth

    fake.serve("POST", "/dna/system/api/v1/auth/token", Reply({"token": "abc"}))
    assert auth.get_token(controller_for("3.1.6")) == "abc"


# --- configuration ---------------------------------------------------------


def test_controllers_file_reads_api_version():
    text = (
        "NAME=a\nCATALYST_IP=10.0.0.1\nCATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n"
        "CATALYST_API_VERSION=3.1.6\n\n"
        "NAME=b\nCATALYST_IP=10.0.0.2\nCATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n"
        "CATALYST_API_VERSION=auto\n\n"
        "NAME=c\nCATALYST_IP=10.0.0.3\nCATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n"
    )
    a, b, c = controllers_from_text(text)
    assert a.api_version == "3.1.6"
    assert a.version.source == "override"
    assert b.api_version == ""
    assert c.api_version == ""


def test_controllers_file_rejects_bad_api_version():
    text = (
        "NAME=a\nCATALYST_IP=10.0.0.1\nCATALYST_USERNAME=u\nCATALYST_PASSWORD=p\n"
        "CATALYST_API_VERSION=three\n"
    )
    with pytest.raises(ControllerConfigError, match="CATALYST_API_VERSION"):
        controllers_from_text(text)


def test_controller_from_environ_reads_api_version(monkeypatch):
    monkeypatch.setenv("CATALYST_IP", "10.0.0.9")
    monkeypatch.setenv("CATALYST_USERNAME", "u")
    monkeypatch.setenv("CATALYST_PASSWORD", "p")
    monkeypatch.setenv("CATALYST_API_VERSION", "3.2.3")
    assert config.controller_from_environ().api_version == "3.2.3"


# --- endpoint selection ----------------------------------------------------


@pytest.mark.parametrize("release", RELEASES)
def test_core_urls_match_across_releases(release):
    controller = controller_for(release)
    base = controller.base_url
    assert controller.auth_url == f"{base}/dna/system/api/v1/auth/token"
    assert controller.devices_url == f"{base}/dna/intent/api/v1/network-device"
    assert controller.devices_sync_url == f"{base}/dna/intent/api/v1/network-device/sync"
    assert controller.modules_url == f"{base}/dna/intent/api/v1/network-device/module"
    assert controller.commands_url == (
        f"{base}/dna/intent/api/v1/network-device-poller/cli/read-request"
    )
    assert controller.sites_url == f"{base}/dna/intent/api/v1/site"
    assert controller.reports_url == f"{base}/dna/intent/api/v1/data/reports"
    assert controller.view_groups_url == f"{base}/dna/intent/api/v1/data/view-groups"


@pytest.mark.parametrize("release,task_path,file_path", [
    ("2.3.7.9", "/api/v1/task/t1", "/api/v1/file/f1"),
    ("2.3.7.11", "/api/v1/task/t1", "/api/v1/file/f1"),
    ("3.1.6", "/dna/intent/api/v1/task/t1", "/dna/intent/api/v1/file/f1"),
    ("3.2.3", "/dna/intent/api/v1/task/t1", "/dna/intent/api/v1/file/f1"),
])
def test_task_and_file_paths_lead_with_the_release_default(release, task_path, file_path):
    controller = controller_for(release)
    assert endpoint_url(controller, "task", task_id="t1") == controller.base_url + task_path
    assert endpoint_url(controller, "file", file_id="f1") == controller.base_url + file_path


def test_default_controller_keeps_original_task_and_file_urls():
    controller = Controller("lab", "lab.example.test", 443, "Basic x", False)
    assert controller.task_base_url.endswith("/api/v1/task")
    assert controller.file_base_url.endswith("/api/v1/file")


def test_path_parameters_are_quoted():
    controller = controller_for("3.1.6")
    url = endpoint_url(controller, "task", task_id="a/b c")
    assert url.endswith("/task/a%2Fb%20c")


@pytest.mark.parametrize("release,present", [
    ("2.3.7.9", False),
    ("2.3.7.11", False),
    ("3.1.6", False),
    ("3.2.3", True),
])
def test_location_server_settings_start_in_3_2(release, present):
    controller = controller_for(release)
    if present:
        assert endpoint_url(controller, "site_location_server_settings", site_id="s1").endswith(
            "/sites/s1/locationServerSettings"
        )
    else:
        with pytest.raises(EndpointUnavailable):
            endpoint_url(controller, "site_location_server_settings", site_id="s1")


@pytest.mark.parametrize("release", RELEASES)
@pytest.mark.parametrize("operation", [
    "site_aaa_settings",
    "site_banner_settings",
    "site_dhcp_settings",
    "site_dns_settings",
    "site_ntp_settings",
    "site_telemetry_settings",
    "site_time_zone_settings",
    "site_image_distribution_settings",
    "site_device_credentials",
])
def test_site_settings_operations_exist_on_every_release(release, operation):
    url = endpoint_url(controller_for(release), operation, site_id="s1")
    assert "/dna/intent/api/v1/sites/s1/" in url


def test_every_operation_has_a_variant_for_every_release():
    for operation, variants in catalyst_endpoints.OPERATIONS.items():
        assert variants, operation
    always = [
        op for op, variants in catalyst_endpoints.OPERATIONS.items()
        if op != "site_location_server_settings"
    ]
    for release in RELEASES:
        controller = controller_for(release)
        for operation in always:
            assert catalyst_endpoints.variants_for(controller, operation), (release, operation)


def test_identical_paths_are_single_min_version_definitions():
    """Core paths are one Variant from the floor up, not copied per patch."""
    from catalyst_versions import min_supported_tuple

    floor = min_supported_tuple()
    for name in (
        "auth_token",
        "network_devices",
        "command_runner_read",
        "site_ntp_settings",
        "site_telemetry_settings",
        "template_details",
    ):
        variants = catalyst_endpoints.OPERATIONS[name]
        assert len(variants) == 1, name
        assert variants[0].since == floor, name
        assert variants[0].until == ()


def test_below_minimum_has_no_core_endpoints():
    controller = controller_for("2.3.5.0")
    with pytest.raises(EndpointUnavailable):
        endpoint_url(controller, "network_devices")


def test_unknown_operation_is_a_key_error():
    with pytest.raises(KeyError):
        endpoint_url(controller_for("3.1.6"), "nope")


# --- fallback --------------------------------------------------------------


def test_call_variants_moves_on_after_missing_path_and_remembers(fake):
    controller = controller_for("2.3.7.9")
    fake.serve("GET", "/dna/intent/api/v1/task/", Reply({"ok": True}))

    def call(url, variant):
        return requests.get(url)

    response, variant = call_variants(controller, "task", call, task_id="t1")
    assert response.status_code == 200
    assert variant.path.startswith("/dna/intent")
    assert fake.paths() == ["/api/v1/task/t1", "/dna/intent/api/v1/task/t1"]

    call_variants(controller, "task", call, task_id="t2")
    assert fake.paths()[2:] == ["/dna/intent/api/v1/task/t2"]


def test_call_variants_returns_first_response_when_all_missing(fake):
    controller = controller_for("2.3.7.9")
    response, variant = call_variants(
        controller, "task", lambda url, v: requests.get(url), task_id="t1"
    )
    assert response.status_code == 404
    assert variant.path == "/api/v1/task/{task_id}"
    assert len(fake.calls) == 3


def test_call_variants_does_not_retry_on_other_errors(fake):
    controller = controller_for("2.3.7.9")
    fake.serve("GET", "/api/v1/task/", Reply({"message": "boom"}, 500))
    response, _variant = call_variants(
        controller, "task", lambda url, v: requests.get(url), task_id="t1"
    )
    assert response.status_code == 500
    assert len(fake.calls) == 1


def test_call_variants_propagates_connection_errors(monkeypatch):
    def boom(url, **kwargs):
        raise requests.exceptions.ConnectionError("down")

    monkeypatch.setattr(requests, "get", boom)
    with pytest.raises(requests.exceptions.ConnectionError):
        call_variants(
            controller_for("3.1.6"), "task", lambda url, v: requests.get(url), task_id="t1"
        )


# Path sets each simulated release serves for the task and file services.
TASK_FILE_SCENARIOS = [
    ("2.3.7.9", ("/api/v1/task/", "/api/v1/file/")),
    ("2.3.7.9", ("/dna/intent/api/v1/task/", "/dna/intent/api/v1/file/")),
    ("2.3.7.11", ("/api/v1/task/", "/api/v1/file/")),
    ("2.3.7.11", ("/dna/intent/api/v1/task/", "/dna/intent/api/v1/file/")),
    ("3.1.6", ("/dna/intent/api/v1/task/", "/dna/intent/api/v1/file/")),
    ("3.1.6", ("/api/v1/task/", "/api/v1/file/")),
    ("3.2.3", ("/dna/intent/api/v1/task/", "/dna/intent/api/v1/file/")),
    ("3.2.3", ("/api/v1/task/", "/api/v1/file/")),
]


@pytest.mark.parametrize("release,prefixes", TASK_FILE_SCENARIOS)
def test_task_polling_and_file_download_per_release(fake, release, prefixes):
    task_prefix, file_prefix = prefixes
    fake.serve("GET", task_prefix, lambda path, kw: done_task(path.rsplit("/", 1)[-1]))
    fake.serve("GET", file_prefix, Reply([{"deviceUuid": "d1", "commandResponses": {}}]))
    controller = controller_for(release)

    task = get_task_by_id("t1", TOKEN, max_retries=2, poll_interval=0, controller=controller)
    assert task["id"] == "t1"
    progress = wait_for_task("t1", TOKEN, timeout=5, poll_interval=0, controller=controller)
    assert extract_file_id(progress) == "f-1"
    rows = download_task_results("f-1", TOKEN, controller=controller)
    assert rows[0]["deviceUuid"] == "d1"
    assert any(path.startswith(task_prefix) for path in fake.paths())
    assert any(path.startswith(file_prefix) for path in fake.paths())


def test_tasks_service_shape_is_normalized_when_both_task_paths_are_missing(fake):
    fake.serve("GET", "/dna/intent/api/v1/tasks/", lambda path, kw: Reply({
        "response": {
            "id": "t1",
            "status": "SUCCESS",
            "startTime": 1,
            "endTime": 5,
            "resultLocation": "/dna/intent/api/v1/file/f-9",
        }
    }))
    controller = controller_for("3.2.3")
    progress = wait_for_task("t1", TOKEN, timeout=5, poll_interval=0, controller=controller)
    assert extract_file_id(progress) == "f-9"


def test_tasks_service_failure_is_reported(fake, capsys):
    fake.serve("GET", "/dna/intent/api/v1/tasks/", Reply({
        "response": {"id": "t1", "status": "FAILURE", "errorMessage": "bad input"},
    }))
    controller = controller_for("3.1.6")
    assert wait_for_task("t1", TOKEN, timeout=5, poll_interval=0, controller=controller) is None
    assert "bad input" in capsys.readouterr().out


def test_tasks_service_pending_keeps_polling(fake):
    states = iter([
        {"id": "t1", "status": "PENDING", "startTime": 1},
        {"id": "t1", "status": "SUCCESS", "startTime": 1, "endTime": 2},
    ])
    fake.serve("GET", "/dna/intent/api/v1/tasks/", lambda path, kw: Reply({"response": next(states)}))
    task = get_task_by_id(
        "t1", TOKEN, max_retries=3, poll_interval=0, controller=controller_for("3.1.6")
    )
    assert task["isError"] is False
    assert "endTime" in task


def test_extract_file_id_reads_a_file_location():
    assert extract_file_id("/dna/intent/api/v1/file/abc-123") == "abc-123"
    assert extract_file_id("/api/v1/file/xyz?x=1") == "xyz"
    assert extract_file_id('{"fileId": "f1"}') == "f1"
    assert extract_file_id("{}") is None
    assert extract_file_id("") is None


# --- tools on every release ------------------------------------------------


@pytest.mark.parametrize("release", RELEASES)
def test_command_runner_pipeline_on_each_release(make_mock_requests, release):
    from run_commands import run_commands

    devices = make_mock_requests(total=45)
    controller = controller_for(release)
    uuids = [d["id"] for d in get_all_devices(TOKEN, controller=controller)]
    records = run_commands(
        ["show version"],
        uuids,
        TOKEN,
        timeout=5,
        poll_interval=0,
        max_retries=0,
        controller=controller,
    )
    assert len(records) == len(devices)


@pytest.mark.parametrize("release", RELEASES)
def test_resync_uses_the_same_path_on_each_release(fake, release):
    fake.serve("PUT", "/dna/intent/api/v1/network-device/sync", Reply({
        "response": {"taskId": "t9", "url": "/api/v1/task/t9"},
    }))
    body = resync_devices(TOKEN, ["d1"], controller=controller_for(release))
    assert body["response"]["taskId"] == "t9"


# --- site fallback ---------------------------------------------------------


def v1_building(site_id="b1"):
    return {
        "id": site_id,
        "name": "HQ",
        "siteNameHierarchy": "Global/Region/HQ",
        "type": "building",
        "additionalInfo": [{
            "nameSpace": "Location",
            "attributes": {
                "address": "1 Example Way", "latitude": "10.5", "longitude": "-20.25",
                "country": "United States", "type": "building",
            },
        }],
    }


@pytest.mark.parametrize("release", RELEASES)
def test_buildings_from_v1_site_api_on_each_release(fake, release):
    fake.serve("GET", "/dna/intent/api/v1/site", Reply({"response": [v1_building()]}))
    buildings = get_buildings(TOKEN, controller=controller_for(release))
    assert buildings[0]["site_id"] == "b1"
    assert buildings[0]["latitude"] == 10.5
    assert buildings[0]["parent_name"] == "Global/Region"
    assert fake.paths() == ["/dna/intent/api/v1/site"]


def test_buildings_fall_back_to_site_design_list_and_building_record(fake):
    fake.serve("GET", "/dna/intent/api/v1/sites", Reply({"response": [
        {"id": "b1", "name": "HQ", "nameHierarchy": "Global/Region/HQ", "type": "building",
         "parentId": "p1"},
        {"id": "a1", "name": "Region", "nameHierarchy": "Global/Region", "type": "area"},
    ]}))
    fake.serve("GET", "/dna/intent/api/v2/buildings/b1", Reply({"response": {
        "id": "b1", "name": "HQ", "parentId": "p1", "address": "1 Example Way",
        "latitude": 10.5, "longitude": -20.25, "country": "United States",
    }}))
    buildings = get_buildings(TOKEN, controller=controller_for("3.2.3"))
    assert len(buildings) == 2
    hq = next(b for b in buildings if b["site_id"] == "b1")
    assert hq["site_name_hierarchy"] == "Global/Region/HQ"
    assert hq["parent_name"] == "Global/Region"
    assert hq["address"] == "1 Example Way"
    assert hq["latitude"] == 10.5
    assert hq["country"] == "United States"


@pytest.mark.parametrize("release", RELEASES)
def test_update_building_v1_on_each_release(fake, release):
    seen = {}

    def put(path, kwargs):
        seen["headers"] = kwargs["headers"]
        seen["body"] = json.loads(kwargs["data"])
        return Reply({"response": {"taskId": "t7", "url": "/api/v1/task/t7"}})

    fake.serve("PUT", "/dna/intent/api/v1/site/b1", put)
    payload = build_update_payload("HQ", "Global/Region", 1.5, 2.5, address="x", country="US")
    resp = update_building(TOKEN, "b1", payload, controller=controller_for(release))
    assert extract_task_id(resp) == "t7"
    assert seen["headers"]["__persistbapioutput"] == "true"
    assert seen["body"]["site"]["building"]["parentName"] == "Global/Region"


def test_update_building_falls_back_to_building_v2(fake):
    seen = {}

    def put(path, kwargs):
        seen["headers"] = kwargs["headers"]
        seen["body"] = json.loads(kwargs["data"])
        return Reply({"response": {"taskId": "t8", "url": "/api/v1/task/t8"}})

    fake.serve("GET", "/dna/intent/api/v2/buildings/b1", Reply({"response": {
        "id": "b1", "parentId": "p1",
    }}))
    fake.serve("PUT", "/dna/intent/api/v2/buildings/b1", put)
    payload = build_update_payload("HQ", "Global/Region", 1.5, 2.5, address="x", country="US")
    resp = update_building(TOKEN, "b1", payload, controller=controller_for("3.2.3"))
    assert extract_task_id(resp) == "t8"
    assert seen["body"] == {
        "name": "HQ", "parentId": "p1", "latitude": 1.5, "longitude": 2.5,
        "address": "x", "country": "US",
    }
    assert "__persistbapioutput" not in seen["headers"]


# --- pagination helper -----------------------------------------------------


def test_paginate_uses_one_based_offsets_and_stops_on_short_page():
    seen = []

    def fetch(offset, limit):
        seen.append((offset, limit))
        return list(range(limit)) if offset < 5 else [0]

    items = paginate(fetch, limit=2)
    assert seen == [(1, 2), (3, 2), (5, 2)]
    assert len(items) == 5


def test_paginate_stops_after_an_exact_empty_page():
    pages = {1: [1, 2], 3: []}
    assert paginate(lambda offset, limit: pages[offset], limit=2) == [1, 2]


def test_same_release_treats_an_unknown_side_as_the_same():
    from catalyst_versions import ApiVersion, same_release

    a = ApiVersion((3, 1, 6), source="detected")
    assert same_release(a, ApiVersion((3, 1, 6, 0), source="override"))
    assert not same_release(a, ApiVersion((3, 2, 3)))
    assert same_release(None, a) and same_release(a, None)
