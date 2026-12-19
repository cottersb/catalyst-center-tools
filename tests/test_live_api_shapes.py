"""
Offline self-tests for live Catalyst Center list, login, release and settings
shapes. Fixtures are invented placeholders; nothing was copied from a controller.
"""

import json
from pathlib import Path

import pytest
import requests

import audit_rules
import catalyst_endpoints
import catalyst_shapes
import config
from audit_engine import (
    FAIL,
    NA,
    PASS,
    AuditClient,
    extract,
    find_site,
    Observation,
    run_audit,
    select_sites,
    site_name,
    site_type,
)
from auth import get_token
from catalyst_endpoints import paginate
from catalyst_shapes import inherited_from, normalize_site, setting_value
from catalyst_versions import parse_version, version_from_payload
from config import load_controllers
from live_shapes import (
    AREA_ID,
    BUILDING_ID,
    FLOOR_ID,
    GLOBAL_ID,
    HtmlReply,
    LIVE_RELEASE_PAYLOAD,
    LOCATION_SERVER_HTML,
    LiveSiteServer,
    SITES_DESIGN,
    SITES_V1,
    live_settings_bodies,
    live_site_page,
    many_v1_sites,
)
from sites import get_sites

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.usefixtures("no_sleep")

MAX_PAGES = 8


def _capped_pages(server, path):
    def fetch(offset, limit):
        server.page_calls += 1
        if server.page_calls > MAX_PAGES:
            raise AssertionError("site list did not terminate after %d pages" % MAX_PAGES)
        reply = server.get(
            "https://lab.example.test%s" % path,
            params={"offset": offset, "limit": limit},
        )
        return reply.json()["response"]
    return fetch


def _ids(records):
    return [item.get("id") for item in records]


# --- config ---------------------------------------------------------------------


def test_differently_named_locations_file_is_ignored(tmp_path, monkeypatch):
    """Missing controllers.env: a file with another name is not loaded."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CATALYST_CONTROLLERS_FILE", raising=False)
    (tmp_path / "controller.env").write_text(
        "\n".join([
            "NAME=campus",
            "CATALYST_IP=ignored.example.test",
            "CATALYST_AUTH_HEADER=Basic abc",
            "",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setenv("CATALYST_IP", "from-env.example.test")
    monkeypatch.setenv("CATALYST_AUTH_HEADER", "Basic from-env")
    monkeypatch.delenv("CATALYST_USERNAME", raising=False)
    monkeypatch.delenv("CATALYST_PASSWORD", raising=False)

    found = load_controllers()
    assert len(found) == 1
    assert found[0].ip == "from-env.example.test"
    assert found[0].name != "campus"
    assert "ignored.example.test" not in (found[0].ip, found[0].name)


def test_missing_catalyst_ip_login_still_sends_http(tmp_path, monkeypatch):
    """
    Missing controllers.env and CATALYST_IP: login is attempted against a
    missing host. A configuration error is not raised before HTTP.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CATALYST_CONTROLLERS_FILE", raising=False)
    (tmp_path / "controller.env").write_text(
        "NAME=campus\nCATALYST_IP=ignored.example.test\nCATALYST_AUTH_HEADER=Basic abc\n",
        encoding="utf-8",
    )
    for key in (
        "CATALYST_IP", "CATALYST_PORT", "CATALYST_AUTH_HEADER",
        "CATALYST_USERNAME", "CATALYST_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)

    found = load_controllers()
    assert found[0].ip in (None, "")

    sent = []

    def fake_request(method, url, headers=None, data=None, verify=None):
        sent.append(url)
        raise requests.exceptions.ConnectionError("missing host")

    monkeypatch.setattr("auth.requests.request", fake_request)
    with pytest.raises(Exception) as excinfo:
        get_token(found[0])
    assert sent, "login sent HTTP instead of stopping on the missing host"
    assert "Failed to obtain token" in str(excinfo.value)


def test_gitignore_covers_the_documented_locations_filename():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in text.splitlines()}
    assert ".env" in lines
    assert "controllers.env" in lines
    # A mistyped locations filename is not listed; the loader ignores it too.
    assert "controller.env" not in lines


# --- release and login ----------------------------------------------------------


def test_parse_version_accepts_a_dotted_build_suffix():
    assert parse_version("2.3.7.10.10001.10") == (2, 3, 7, 10)


def test_version_from_payload_ignores_schema_version_and_extra_keys():
    assert version_from_payload(LIVE_RELEASE_PAYLOAD) == (2, 3, 7, 10)
    assert LIVE_RELEASE_PAYLOAD["version"] == "1.5.1"
    assert "displayVersion" in LIVE_RELEASE_PAYLOAD["response"]


def test_detect_version_reads_dotted_build_and_extra_keys(monkeypatch, real_detect_version, capsys):
    def fake_get(url, headers=None, params=None, verify=True, timeout=None):
        if url.endswith("/dna/intent/api/v1/dnac-release"):
            return _JsonReply(LIVE_RELEASE_PAYLOAD)
        return _JsonReply({"message": "not found"}, 404)

    monkeypatch.setattr(requests, "get", fake_get)
    controller = config.Controller("campus", "campus.example.test", 443, "Basic x", False)
    version = real_detect_version(controller, "tok")
    assert version.text == "2.3.7.10"
    assert version.source == "detected"
    assert version.tested
    assert "API version 2.3.7.10 (detected)" in capsys.readouterr().out


def test_get_token_accepts_a_body_with_only_token(monkeypatch, real_detect_version):
    import auth
    import catalyst_versions

    monkeypatch.setattr(catalyst_versions, "detect_version", real_detect_version)

    def fake_request(method, url, headers=None, data=None, verify=None):
        assert method == "POST"
        return _JsonReply({"Token": "abc"})

    def fake_get(url, headers=None, params=None, verify=True, timeout=None):
        if url.endswith("/dna/intent/api/v1/dnac-release"):
            return _JsonReply(LIVE_RELEASE_PAYLOAD)
        return _JsonReply({"message": "not found"}, 404)

    monkeypatch.setattr(auth.requests, "request", fake_request)
    monkeypatch.setattr(requests, "get", fake_get)
    controller = config.Controller("campus", "campus.example.test", 443, "Basic x", False)
    assert get_token(controller) == "abc"
    assert controller.version.text == "2.3.7.10"


class _JsonReply:
    def __init__(self, body, status=200):
        self._body = body
        self.status_code = status
        self.text = json.dumps(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if not 200 <= self.status_code < 300:
            raise requests.exceptions.HTTPError("Status %s" % self.status_code)


# --- GET /site paging -----------------------------------------------------------


def test_live_site_pager_can_return_more_rows_than_limit_and_repeat_global():
    records = list(SITES_V1)
    assert len(live_site_page(records, 1, 1)) == 2
    assert len(live_site_page(records, 1, 2)) == 3
    past = live_site_page(records, 5, 500)
    assert _ids(past) == [GLOBAL_ID]
    assert live_site_page(records, 500, 500)[0]["id"] == GLOBAL_ID
    assert live_site_page(records, 501, 500)[0]["id"] == GLOBAL_ID


def test_paginate_and_get_sites_terminate_on_a_short_live_inventory(monkeypatch):
    server = LiveSiteServer(monkeypatch)
    items = paginate(_capped_pages(server, "/dna/intent/api/v1/site"), limit=500)
    assert _ids(items) == _ids(SITES_V1)
    assert items.count(items[0]) == 1

    server.page_calls = 0
    listed = get_sites("tok", controller=server.controller, for_settings=False)
    assert _ids(listed) == _ids(SITES_V1)
    assert _ids(listed).count(GLOBAL_ID) == 1
    assert server.page_calls <= MAX_PAGES


def test_exact_page_size_inventory_documents_duplicate_global(monkeypatch):
    """
    With live /site paging, a request past the last record returns Global.
    List helpers that stop on a short page then collect Global a second time
    when the inventory size is an exact multiple of the page size.
    """
    records = many_v1_sites(500)
    server = LiveSiteServer(monkeypatch, v1_sites=records, design_sites=[])
    items = paginate(_capped_pages(server, "/dna/intent/api/v1/site"), limit=500)
    assert len(items) == 501
    assert _ids(items).count(GLOBAL_ID) == 2
    assert items[-1]["id"] == GLOBAL_ID

    server.page_calls = 0
    listed = get_sites("tok", controller=server.controller, for_settings=False)
    assert len(listed) == 501
    assert _ids(listed).count(GLOBAL_ID) == 2


# --- GET /sites shapes ----------------------------------------------------------


def test_sites_global_has_no_name_hierarchy_and_type_global():
    global_row = next(row for row in SITES_DESIGN if row["id"] == GLOBAL_ID)
    assert "nameHierarchy" not in global_row
    assert global_row["type"] == "global"
    child = next(row for row in SITES_DESIGN if row["id"] == AREA_ID)
    assert child["nameHierarchy"] == "Global/site_a"


def test_normalize_site_and_find_global_without_name_hierarchy():
    normalized = [normalize_site(row, "sites_v1") for row in SITES_DESIGN]
    global_site = next(row for row in normalized if row["id"] == GLOBAL_ID)
    assert global_site.get("siteNameHierarchy") == ""
    assert site_name(global_site) == "Global"
    assert site_type(global_site) == "global"
    assert find_site(normalized, "Global")["id"] == GLOBAL_ID
    child = next(row for row in normalized if row["id"] == AREA_ID)
    assert child["siteNameHierarchy"] == "Global/site_a"
    areas = select_sites(normalized, types=["area"])
    assert GLOBAL_ID not in _ids(areas)


def test_get_sites_for_settings_reads_live_design_list(monkeypatch):
    server = LiveSiteServer(monkeypatch)
    listed = get_sites("tok", controller=server.controller, for_settings=True)
    assert set(_ids(listed)) == {GLOBAL_ID, AREA_ID, BUILDING_ID, FLOOR_ID}
    assert _ids(listed).count(GLOBAL_ID) == 1
    global_site = next(row for row in listed if row["id"] == GLOBAL_ID)
    assert site_name(global_site) == "Global"
    assert find_site(listed, "Global")["id"] == GLOBAL_ID
    # Empty page past the end: one collect with page size 500 stops after the
    # short first page; a paged walk with a small limit sees [] past the end.
    assert server.live_sites_empty_past_end()
    building = next(row for row in listed if row["id"] == BUILDING_ID)
    assert building["additionalInfo"][0]["nameSpace"] == "Location"


def test_sites_empty_page_past_the_end(monkeypatch):
    server = LiveSiteServer(monkeypatch)
    monkeypatch.setattr(catalyst_endpoints, "PAGE_LIMIT", 2)
    listed = get_sites("tok", controller=server.controller, for_settings=True)
    assert set(_ids(listed)) == {GLOBAL_ID, AREA_ID, BUILDING_ID, FLOOR_ID}
    assert _ids(listed).count(GLOBAL_ID) == 1
    offsets = [params.get("offset") for path, params in server.calls
               if path == "/dna/intent/api/v1/sites"]
    assert 1 in offsets
    assert max(offsets) >= 3


# --- GET /site record shapes ----------------------------------------------------


def test_v1_site_records_have_no_top_level_type():
    for row in SITES_V1:
        assert "type" not in row


def test_v1_global_additional_info_is_empty_and_floor_has_map_namespaces():
    global_row = next(row for row in SITES_V1 if row["id"] == GLOBAL_ID)
    assert global_row["additionalInfo"] == []
    assert site_type(global_row) == ""
    floor = next(row for row in SITES_V1 if row["id"] == FLOOR_ID)
    namespaces = [block["nameSpace"] for block in floor["additionalInfo"]]
    assert namespaces == ["Location", "mapsSummary", "mapGeometry"]
    assert site_type(floor) == "floor"
    building = next(row for row in SITES_V1 if row["id"] == BUILDING_ID)
    assert site_type(building) == "building"


def test_get_sites_v1_live_records_keep_empty_global_type(monkeypatch):
    server = LiveSiteServer(monkeypatch)
    listed = get_sites("tok", controller=server.controller, for_settings=False)
    global_site = next(row for row in listed if row["id"] == GLOBAL_ID)
    assert global_site.get("additionalInfo") == []
    assert site_type(global_site) == ""
    assert find_site(listed, "Global")["id"] == GLOBAL_ID


# --- settings bodies ------------------------------------------------------------


def _rule(key):
    return next(rule for rule in audit_rules.DEFAULT_RULES if rule.key == key)


def test_live_settings_bodies_carry_version_nulls_and_empty_sections():
    bodies = live_settings_bodies()
    for body in bodies.values():
        assert body["version"] == "1.5.1"
    creds = bodies["site_device_credentials"]["response"]
    assert creds["snmpv2cReadCredentialsId"] is None
    assert creds["httpReadCredentialsId"] is None
    assert bodies["site_aaa_settings"]["response"]["aaaClient"] == {}
    assert bodies["site_image_distribution_settings"]["response"]["imageDistribution"] == {}
    telemetry = bodies["site_telemetry_settings"]["response"]
    assert telemetry["snmpTraps"]["externalTrapServers"] == []
    assert telemetry["syslogs"]["externalSyslogServers"] == []
    assert "sharedSecret" not in bodies["site_aaa_settings"]["response"]["aaaNetwork"]
    assert bodies["site_banner_settings"]["response"]["banner"] == {"type": "Builtin"}


def test_extract_live_settings_presence_and_null_credentials():
    bodies = live_settings_bodies()
    aaa = extract(_rule("aaa.network"), Observation("ok", bodies["site_aaa_settings"]), "id")
    assert aaa.status == "value"
    assert aaa.value["serverType"] == "ISE"
    assert extract(_rule("aaa.client"), Observation("ok", bodies["site_aaa_settings"]), "id").status == "empty"
    banner = extract(_rule("banner"), Observation("ok", bodies["site_banner_settings"]), "id")
    assert banner.status == "value"
    assert banner.value == {"type": "Builtin"}
    image = extract(
        _rule("image_distribution.servers"),
        Observation("ok", bodies["site_image_distribution_settings"]),
        "id",
    )
    assert image.status == "empty"
    snmp = extract(
        _rule("device_credentials.snmp"),
        Observation("ok", bodies["site_device_credentials"]),
        "id",
    )
    assert snmp.status == "value"
    assert snmp.value == {"credentialsId": "cred-snmp"}
    traps = extract(
        _rule("telemetry.snmp_traps_builtin"),
        Observation("ok", bodies["site_telemetry_settings"]),
        "id",
    )
    assert traps.value is True


def test_inherited_markers_on_application_visibility_not_on_collector():
    body = live_settings_bodies(inherited=(GLOBAL_ID, "Global"))["site_telemetry_settings"]
    parent = body["response"]["applicationVisibility"]
    collector = parent["collector"]
    assert parent["inheritedSiteId"] == GLOBAL_ID
    assert "inheritedSiteId" not in collector
    value, section = setting_value(body, ["applicationVisibility.collector.collectorType"])
    assert value == "Builtin"
    assert inherited_from(section, AREA_ID) is None
    wired, wired_section = setting_value(body, ["applicationVisibility.enableOnWiredAccessDevices"])
    assert wired is False
    assert inherited_from(wired_section, AREA_ID) == (GLOBAL_ID, "Global")
    collector_cell = extract(
        _rule("telemetry.app_visibility_collector"),
        Observation("ok", body),
        AREA_ID,
    )
    wired_cell = extract(
        _rule("telemetry.app_visibility_wired"),
        Observation("ok", body),
        AREA_ID,
    )
    assert collector_cell.inherited is None
    assert wired_cell.inherited == (GLOBAL_ID, "Global")


def test_site_audit_labels_inherited_collector_from_live_bodies(monkeypatch):
    server = LiveSiteServer(monkeypatch)
    server.set_settings(GLOBAL_ID)
    server.set_settings(AREA_ID, inherited=(GLOBAL_ID, "Global"))
    server.set_settings(BUILDING_ID, inherited=(GLOBAL_ID, "Global"))
    server.set_settings(FLOOR_ID, inherited=(GLOBAL_ID, "Global"))
    client = AuditClient(server.controller, "tok", delay=0, retries=0)
    result = run_audit(
        client, audit_rules.DEFAULT_RULES, baseline_ref="Global", log=lambda *_: None,
    )
    wired = result.cells[(AREA_ID, "telemetry.app_visibility_wired")]
    collector = result.cells[(AREA_ID, "telemetry.app_visibility_collector")]
    assert wired.status == PASS
    assert wired.inherited == "inherited from Global"
    assert collector.status == PASS
    # Markers sit on applicationVisibility; the collector path reads the nested
    # object, so this cell is not labelled inherited.
    assert collector.inherited == ""
    assert result.cells[(GLOBAL_ID, "aaa.client")].status == FAIL
    assert result.cells[(GLOBAL_ID, "image_distribution.servers")].status == FAIL
    assert result.cells[(GLOBAL_ID, "banner")].status == PASS
    assert result.cells[(GLOBAL_ID, "aaa.network")].status == PASS


# --- location server HTML 404 ---------------------------------------------------


def test_location_server_html_404_is_not_available(monkeypatch):
    server = LiveSiteServer(monkeypatch, release="3.2.3")
    for site_id in (GLOBAL_ID, AREA_ID, BUILDING_ID, FLOOR_ID):
        server.set_settings(site_id)
        server.overrides[(site_id, "site_location_server_settings")] = HtmlReply(
            LOCATION_SERVER_HTML, 404
        )
    rules = audit_rules.apply_overrides({"location_server": "presence"})
    client = AuditClient(server.controller, "tok", delay=0, retries=0)
    result = run_audit(client, rules, baseline_ref="Global", log=lambda *_: None)
    cell = result.cells[(AREA_ID, "location_server")]
    assert cell.status == NA
    assert "HTTP 404" in cell.reason
    assert any("locationServerSettings" in path for path, _params in server.calls)
    # HTML body must not be parsed as JSON to decide availability.
    html = HtmlReply(LOCATION_SERVER_HTML, 404)
    with pytest.raises(ValueError):
        html.json()
