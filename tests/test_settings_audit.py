"""
Cross-site settings audit, against simulated controllers.

The fake controller serves the per-site settings paths each supported release
documents, with response bodies written from the API descriptions. Nothing here
was captured from a live controller.
"""

import copy
import json
import re
from urllib.parse import urlparse

import pytest
import requests
from openpyxl import load_workbook

import audit_engine
import audit_rules
import catalyst_endpoints
import catalyst_shapes
import config
import settings_audit
import site_audit
import sites as sites_api
from audit_engine import (
    ERROR,
    FAIL,
    NA,
    PASS,
    AuditClient,
    AuditError,
    Extracted,
    canonical,
    judge,
    run_audit,
    select_sites,
)
from audit_report import failure_rows, write_workbook
from config import Controller

RELEASES = ["2.3.7.9", "2.3.7.11", "3.1.6", "3.2.3"]
SECRET = "placeholder-secret-value"

ENDPOINTS = {
    "aaaSettings": "site_aaa_settings",
    "bannerSettings": "site_banner_settings",
    "dhcpSettings": "site_dhcp_settings",
    "dnsSettings": "site_dns_settings",
    "ntpSettings": "site_ntp_settings",
    "telemetrySettings": "site_telemetry_settings",
    "timeZoneSettings": "site_time_zone_settings",
    "imageDistributionSettings": "site_image_distribution_settings",
    "deviceCredentials": "site_device_credentials",
    "locationServerSettings": "site_location_server_settings",
}


def controller_for(release, name="lab"):
    return Controller(name, f"{name}.example.test", 443, "Basic x", False, api_version=release)


class Reply:
    def __init__(self, body=None, status=200, headers=None):
        self._body = body
        self.status_code = status
        self.text = json.dumps(body) if body is not None else ""
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def raise_for_status(self):
        if not 200 <= self.status_code < 300:
            raise requests.exceptions.HTTPError(f"Status {self.status_code}")


def site_record(site_id, name, hierarchy, kind):
    return {
        "id": site_id,
        "name": name,
        "siteNameHierarchy": hierarchy,
        "additionalInfo": [{"nameSpace": "Location", "attributes": {"type": kind}}],
    }


SITES = [
    site_record("id-global", "Global", "Global", "area"),
    site_record("id-a", "site_a", "Global/site_a", "area"),
    site_record("id-b", "site_b", "Global/site_a/site_b", "building"),
    site_record("id-c", "site_c", "Global/site_c", "building"),
    site_record("id-f", "floor_1", "Global/site_a/site_b/floor_1", "floor"),
]


def section(body, inherited=None):
    if inherited:
        body = dict(body, inheritedSiteId=inherited[0], inheritedSiteName=inherited[1])
    return body


def settings_for(
    ntp=("ntp1.example.com",),
    dns=("198.51.100.1",),
    dhcp=("192.0.2.10",),
    tz="GMT",
    banner="Authorized use only",
    wired=True,
    wireless=True,
    inherited=None,
    cli="cred-1",
):
    """Response bodies per operation for one site's effective settings."""
    def wrap(inner):
        return {"response": inner}

    return {
        "site_ntp_settings": wrap({"ntp": section({"servers": list(ntp)}, inherited)}),
        "site_dns_settings": wrap({
            "dns": section({"domainName": "example.com", "dnsServers": list(dns)}, inherited)
        }),
        "site_dhcp_settings": wrap({"dhcp": section({"servers": list(dhcp)}, inherited)}),
        "site_time_zone_settings": wrap({"timeZone": section({"identifier": tz}, inherited)}),
        "site_banner_settings": wrap({
            "banner": section({"type": "Custom", "message": banner}, inherited)
        }),
        "site_aaa_settings": wrap({
            "aaaNetwork": section({
                "serverType": "AAA",
                "protocol": "RADIUS",
                "primaryServerIp": "192.0.2.20",
                "sharedSecret": SECRET,
            }, inherited),
            "aaaClient": section({
                "serverType": "AAA",
                "protocol": "RADIUS",
                "primaryServerIp": "192.0.2.21",
                "sharedSecret": SECRET,
            }, inherited),
        }),
        "site_telemetry_settings": wrap({
            "wiredDataCollection": section({"enableWiredDataCollection": wired}, inherited),
            "wirelessTelemetry": section({"enableWirelessTelemetry": wireless}, inherited),
            "snmpTraps": section({"useBuiltinTrapServer": True}, inherited),
            "syslogs": section({"useBuiltinSyslogServer": True}, inherited),
            "applicationVisibility": {
                "collector": {"collectorType": "Builtin"},
                "enableOnWiredAccessDevices": False,
            },
        }),
        "site_image_distribution_settings": wrap({
            "imageDistribution": section({"servers": ["192.0.2.30"]}, inherited)
        }),
        "site_device_credentials": wrap({
            "cliCredentialsId": section({"credentialsId": cli}, inherited),
            "snmpv3CredentialsId": section({"credentialsId": "cred-snmp"}, inherited),
        }),
        "site_location_server_settings": wrap({"locationServer": {"enabled": True}}),
    }


class Fleet:
    """
    A simulated controller: the site list plus per-site settings endpoints.

    served(release) decides which settings paths exist; the rest answer 404.
    """

    def __init__(self, monkeypatch, release, sites=None):
        self.release = release
        self.sites = copy.deepcopy(sites or SITES)
        self.settings = {}
        self.overrides = {}
        self.calls = []
        self.logins = 0
        monkeypatch.setattr(requests, "get", self.get)

    def set_settings(self, site_id, **kwargs):
        self.settings[site_id] = settings_for(**kwargs)

    def served(self, operation):
        if operation == "site_location_server_settings":
            return self.release == "3.2.3"
        return True

    def get(self, url, headers=None, params=None, verify=True, timeout=None):
        path = urlparse(url).path
        self.calls.append((path, dict(params or {}), dict(headers or {})))
        if path == "/dna/intent/api/v1/site":
            offset = int((params or {}).get("offset", 1))
            limit = int((params or {}).get("limit", 500))
            page = self.sites[offset - 1: offset - 1 + limit]
            return Reply({"response": page})
        match = re.fullmatch(r"/dna/intent/api/v1/sites/([^/]+)/(\w+)", path)
        if not match:
            return Reply({"message": "not found"}, 404)
        site_id, endpoint = match.groups()
        operation = ENDPOINTS.get(endpoint)
        if operation is None or not self.served(operation):
            return Reply({"message": "not found"}, 404)
        override = self.overrides.get((site_id, operation))
        if override is not None:
            if isinstance(override, Exception):
                raise override
            if callable(override):
                return override()
            return override
        body = self.settings.get(site_id, {}).get(operation)
        if body is None:
            return Reply({"response": {}})
        return Reply(body)

    def settings_calls(self, site_id=None):
        return [
            c for c in self.calls
            if "/sites/" in c[0] and (site_id is None or f"/sites/{site_id}/" in c[0])
        ]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(audit_engine.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


@pytest.fixture
def make_fleet(monkeypatch):
    def build(release, **kwargs):
        controller = controller_for(release)
        return Fleet(monkeypatch, release, **kwargs), controller
    return build


def standard_fleet(make_fleet, release):
    fleet, controller = make_fleet(release)
    fleet.set_settings("id-global")
    fleet.set_settings("id-a")
    fleet.set_settings(
        "id-b", ntp=("ntp2.example.com",), dns=("198.51.100.2",), banner="Other text"
    )
    fleet.set_settings("id-c", ntp=(), wired=False)
    fleet.set_settings("id-f", inherited=("id-a", "site_a"))
    return fleet, controller


def audit(controller, rules=audit_rules.DEFAULT_RULES, **kwargs):
    client = AuditClient(controller, "tok", delay=0, retries=2)
    kwargs.setdefault("baseline_ref", "Global/site_a")
    return run_audit(client, rules, log=lambda *_: None, **kwargs)


def cell(result, site_id, key):
    return result.cells[(site_id, key)]


# --- per supported release ---------------------------------------------------------


@pytest.mark.parametrize("release", RELEASES)
def test_audit_each_release(make_fleet, release):
    fleet, controller = standard_fleet(make_fleet, release)
    result = audit(controller)

    assert result.baseline["id"] == "id-a"
    assert result.sites[0]["id"] == "id-a"
    assert {s["id"] for s in result.sites} == {s["id"] for s in SITES}

    # Site specific values may differ without failing.
    assert cell(result, "id-b", "ntp.servers").status == PASS
    assert cell(result, "id-b", "ntp.servers").value == "ntp2.example.com"
    assert cell(result, "id-b", "dns.servers").status == PASS
    assert cell(result, "id-b", "banner").status == PASS

    # Not set is a failure for a presence check.
    unset = cell(result, "id-c", "ntp.servers")
    assert (unset.status, unset.reason) == (FAIL, "not set")

    # A hard check must equal the baseline.
    wired = cell(result, "id-c", "telemetry.wired_data_collection")
    assert wired.status == FAIL
    assert (wired.value, wired.expected) == ("false", "true")
    assert cell(result, "id-b", "telemetry.wired_data_collection").status == PASS
    assert cell(result, "id-a", "telemetry.wired_data_collection").reason == "baseline"

    # Inherited values count as set and are labelled.
    inherited = cell(result, "id-f", "ntp.servers")
    assert inherited.status == PASS
    assert inherited.inherited == "inherited from site_a"
    assert cell(result, "id-a", "ntp.servers").inherited == ""

    assert result.exit_status == 2
    keys = {(c.site_id, c.key) for c in result.problems()}
    assert keys == {("id-c", "ntp.servers"), ("id-c", "telemetry.wired_data_collection")}


@pytest.mark.parametrize("release", RELEASES)
def test_every_release_reads_the_same_per_site_paths(make_fleet, release):
    fleet, controller = standard_fleet(make_fleet, release)
    audit(controller)
    paths = {c[0] for c in fleet.settings_calls("id-b")}
    assert paths == {
        f"/dna/intent/api/v1/sites/id-b/{name}"
        for name in ENDPOINTS if name != "locationServerSettings"
    }
    assert all(c[1] == {"_inherited": "true"} for c in fleet.settings_calls())
    assert all(c[2]["X-Auth-Token"] == "tok" for c in fleet.settings_calls())


@pytest.mark.parametrize("release,served", [
    ("2.3.7.9", False), ("2.3.7.11", False), ("3.1.6", False), ("3.2.3", True),
])
def test_location_server_is_version_specific(make_fleet, release, served):
    fleet, controller = standard_fleet(make_fleet, release)
    rules = audit_rules.apply_overrides({"location_server": "presence"})
    result = audit(controller, rules)
    status = cell(result, "id-b", "location_server").status
    assert status == (PASS if served else NA)
    if not served:
        assert "not available" in cell(result, "id-b", "location_server").reason
        # Registry knows the release lacks it; no request is sent.
        assert not [c for c in fleet.calls if "locationServer" in c[0]]
    assert result.counts()[NA] == (0 if served else len(SITES))


def test_location_server_unavailable_on_404_for_unlisted_release(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.2.3")
    fleet.release = "3.1.6"
    rules = audit_rules.apply_overrides({"location_server": "presence"})
    result = audit(controller, rules)
    assert cell(result, "id-b", "location_server").status == NA
    assert "HTTP 404" in cell(result, "id-b", "location_server").reason


def test_default_rules_classify_site_specific_and_fixed_settings():
    modes = {r.key: r.mode for r in audit_rules.DEFAULT_RULES}
    for key in ("ntp.servers", "aaa.network", "dns.servers", "dhcp.servers", "banner", "time_zone"):
        assert modes[key] == "presence"
    assert modes["telemetry.wired_data_collection"] == "match"
    assert modes["location_server"] == "ignore"


# --- partial failures, retries, pacing ---------------------------------------------------


def test_failing_endpoint_is_an_error_not_an_abort(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    fleet.overrides[("id-b", "site_dns_settings")] = Reply({"message": "boom"}, 500)
    fleet.overrides[("id-c", "site_ntp_settings")] = requests.exceptions.ConnectionError("down")
    result = audit(controller)

    failed = cell(result, "id-b", "dns.servers")
    assert failed.status == ERROR
    assert failed.reason == "HTTP 500: boom"
    assert cell(result, "id-c", "ntp.servers").status == ERROR
    assert "ConnectionError" in cell(result, "id-c", "ntp.servers").reason
    assert cell(result, "id-b", "ntp.servers").status == PASS
    assert cell(result, "id-f", "ntp.servers").status == PASS
    assert result.exit_status == 2


def test_baseline_endpoint_error_makes_dependent_hard_checks_errors(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    fleet.overrides[("id-a", "site_telemetry_settings")] = Reply({}, 503)
    result = audit(controller)
    other = cell(result, "id-b", "telemetry.wired_data_collection")
    assert other.status == ERROR
    assert other.reason.startswith("baseline value unavailable")


def test_non_json_body_is_an_error(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    fleet.overrides[("id-b", "site_banner_settings")] = Reply(None, 200)
    result = audit(controller)
    assert cell(result, "id-b", "banner").reason == "response was not JSON"


def test_retry_after_on_429(monkeypatch, make_fleet, no_sleep):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    replies = [Reply({}, 429, {"Retry-After": "7"}), Reply({}, 429)]
    original = fleet.settings["id-b"]["site_ntp_settings"]

    def flaky():
        return replies.pop(0) if replies else Reply(original)

    fleet.overrides[("id-b", "site_ntp_settings")] = flaky
    result = audit(controller)
    assert cell(result, "id-b", "ntp.servers").status == PASS
    assert result.retried == 2
    assert 7 in no_sleep
    assert 2.0 in no_sleep  # exponential backoff after the first retry


def test_retries_are_bounded(make_fleet, no_sleep):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    fleet.overrides[("id-b", "site_ntp_settings")] = Reply({}, 429)
    result = audit(controller)
    assert cell(result, "id-b", "ntp.servers").reason == "HTTP 429"
    assert len([c for c in fleet.calls if c[0].endswith("id-b/ntpSettings")]) == 3


def test_retry_wait_is_capped(monkeypatch, make_fleet, no_sleep):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    replies = [
        Reply({}, 429, {"Retry-After": "3600"}),
        Reply(fleet.settings["id-b"]["site_ntp_settings"]),
    ]
    fleet.overrides[("id-b", "site_ntp_settings")] = lambda: replies.pop(0)
    result = audit(controller)
    assert max(no_sleep) == audit_engine.MAX_WAIT_SECONDS
    assert cell(result, "id-b", "ntp.servers").status == PASS


def test_requests_are_paced(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    client = AuditClient(controller, "tok", delay=0.5, retries=0, sleep=sleep, clock=lambda: now[0])
    run_audit(client, audit_rules.DEFAULT_RULES, baseline_ref="id-a", site_patterns=["id-b"],
              log=lambda *_: None)
    assert sleeps and all(abs(s - 0.5) < 1e-9 for s in sleeps)
    assert len(fleet.settings_calls()) > 10


def test_login_is_refreshed_once_on_401(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    state = {"expired": True}
    original = fleet.settings["id-b"]["site_ntp_settings"]

    def check():
        if state["expired"]:
            return Reply({}, 401)
        return Reply(original)

    fleet.overrides[("id-b", "site_ntp_settings")] = check

    def refresh():
        state["expired"] = False
        return "fresh"

    client = AuditClient(controller, "old", delay=0, retries=0, refresh=refresh)
    result = run_audit(client, audit_rules.DEFAULT_RULES, baseline_ref="id-a",
                       site_patterns=["id-b"], log=lambda *_: None)
    assert cell(result, "id-b", "ntp.servers").status == PASS
    tokens = [c[2]["X-Auth-Token"] for c in fleet.calls if c[0].endswith("id-b/ntpSettings")]
    assert tokens == ["old", "fresh"]


# --- sites -------------------------------------------------------------------------


def test_site_list_pagination(monkeypatch, make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    monkeypatch.setattr(catalyst_endpoints, "PAGE_LIMIT", 2)
    result = audit(controller)
    offsets = [c[1]["offset"] for c in fleet.calls if c[0] == "/dna/intent/api/v1/site"]
    assert offsets == [1, 3, 5]
    assert len(result.sites) == len(SITES)


def test_select_sites_by_glob_id_type():
    names = lambda sel: [s["name"] for s in sel]
    assert names(select_sites(SITES, ["Global/site_a/*"])) == ["site_b", "floor_1"]
    assert names(select_sites(SITES, ["id-c", "global/SITE_A"])) == ["site_c", "site_a"]
    assert names(select_sites(SITES, None, ["building"])) == ["site_b", "site_c"]
    assert names(select_sites(SITES, ["Global/*"], ["floor"])) == ["floor_1"]
    with pytest.raises(AuditError, match="no site matches"):
        select_sites(SITES, ["Global/nope"])


def test_subset_still_includes_the_baseline_first(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    result = audit(controller, site_patterns=["id-c"])
    assert [s["id"] for s in result.sites] == ["id-a", "id-c"]
    assert fleet.settings_calls("id-b") == []


def test_baseline_by_id_and_plain_name(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    assert audit(controller, baseline_ref="id-a", site_patterns=["id-c"]).baseline["id"] == "id-a"
    assert audit(controller, baseline_ref="site_a", site_patterns=["id-c"]).baseline["id"] == "id-a"


def test_unknown_or_ambiguous_baseline(make_fleet):
    twin = SITES + [site_record("id-x", "site_c", "Global/other/site_c", "building")]
    fleet, controller = make_fleet("3.1.6", sites=twin)
    with pytest.raises(AuditError, match="not found"):
        audit(controller, baseline_ref="Global/nope")
    with pytest.raises(AuditError, match="ambiguous"):
        audit(controller, baseline_ref="site_c")


def test_baseline_required_only_for_match_rules(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    with pytest.raises(AuditError, match="baseline site is required"):
        audit(controller, baseline_ref=None)
    presence_only = audit_rules.apply_overrides({
        r.key: "presence" for r in audit_rules.DEFAULT_RULES if r.mode == "match"
    })
    result = audit(controller, presence_only, baseline_ref=None)
    assert result.baseline is None
    assert result.cells[("id-b", "ntp.servers")].status == PASS


def test_site_listing_failure_is_fatal_for_the_controller(monkeypatch, make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    monkeypatch.setattr(requests, "get", lambda *a, **k: Reply({}, 500))
    with pytest.raises(AuditError, match="could not list sites"):
        audit(controller)


# --- rules -----------------------------------------------------------------------


def test_override_changes_classification_and_expected_value(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    rules = audit_rules.apply_overrides({
        "ntp.servers": "match",
        "telemetry.wireless": {"expected": False},
        "banner": "ignore",
        "dns.servers": {"paths": ["dns.nothing"]},
    })
    by_key = {r.key: r for r in rules}
    assert by_key["ntp.servers"].mode == "match"
    assert by_key["telemetry.wireless"].mode == "match"
    assert by_key["telemetry.wireless"].expected is False

    result = audit(controller, rules)
    assert ("id-b", "banner") not in result.cells
    assert cell(result, "id-b", "ntp.servers").status == FAIL  # now a hard check
    assert cell(result, "id-a", "telemetry.wireless").status == FAIL  # expected false
    assert cell(result, "id-b", "dns.servers").reason == "not set"


@pytest.mark.parametrize("overrides,message", [
    ({"nope": "presence"}, "unknown setting"),
    ({"ntp.servers": "sometimes"}, "mode must be one of"),
    ({"ntp.servers": {"mode": "presence", "expected": 1}}, "expected only applies"),
    ({"ntp.servers": {"mode": "match", "color": 1}}, "unknown field"),
    ({"ntp.servers": {"paths": []}}, "paths must be"),
    ({"ntp.servers": 5}, "mode name or an object"),
    ([], "must be an object"),
])
def test_invalid_overrides(overrides, message):
    with pytest.raises(audit_rules.RulesError, match=message):
        audit_rules.apply_overrides(overrides)


def test_load_config_errors(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    with pytest.raises(audit_rules.RulesError, match="not valid JSON"):
        audit_rules.load_config(bad)
    extra = tmp_path / "extra.json"
    extra.write_text('{"colour": 1}')
    with pytest.raises(audit_rules.RulesError, match="unknown key"):
        audit_rules.load_config(extra)
    with pytest.raises(audit_rules.RulesError, match="cannot read"):
        audit_rules.load_config(tmp_path / "missing.json")


@pytest.mark.parametrize("name,key", [
    ("audit.example.json", "baseline_controller"),
    ("site_audit.example.json", "baseline"),
])
def test_example_configs_are_valid(name, key):
    cfg = audit_rules.load_config(name)
    assert key in cfg
    rules = audit_rules.apply_overrides(cfg["rules"])
    assert {r.key: r.mode for r in rules}["location_server"] == "presence"


def test_every_rule_names_a_registered_operation():
    import catalyst_endpoints

    for rule in audit_rules.DEFAULT_RULES:
        assert rule.operation in catalyst_endpoints.OPERATIONS
        assert rule.paths and rule.mode in audit_rules.MODES


# --- judging ---------------------------------------------------------------------


def rule(key):
    return next(r for r in audit_rules.DEFAULT_RULES if r.key == key)


def value(v, inherited=None):
    return Extracted("value", value=v, inherited=inherited)


def test_list_order_does_not_matter_for_match():
    r = audit_rules.apply_overrides({"dhcp.servers": "match"})
    r = next(x for x in r if x.key == "dhcp.servers")
    site = SITES[1]
    verdict = judge(r, value(["b", "a"]), value(["a", "b"]), False, site)
    assert verdict.status == PASS
    assert judge(r, value(["a"]), value(["a", "b"]), False, site).status == FAIL


def test_canonical_ignores_blank_members():
    assert canonical(["a", "", None]) == canonical(["a"])
    assert canonical({"a": "x ", "b": ""}) == canonical({"a": "x"})
    assert canonical([]) is None


def test_false_is_a_set_value_for_presence():
    r = rule("telemetry.wireless")
    presence = audit_rules.apply_overrides({"telemetry.wireless": "presence"})
    r = next(x for x in presence if x.key == "telemetry.wireless")
    assert judge(r, value(False), None, False, SITES[1]).status == PASS


def test_judge_na_and_error_pass_through():
    r = rule("ntp.servers")
    assert judge(r, Extracted("na", reason="x"), None, False, SITES[1]).status == NA
    assert judge(r, Extracted("error", reason="y"), None, False, SITES[1]).reason == "y"


def test_setting_value_ignores_secrets_and_inheritance_markers():
    body = {"response": {"aaaNetwork": {
        "serverType": "AAA", "sharedSecret": SECRET, "inheritedSiteId": "p",
        "primaryServerIp": "192.0.2.1",
    }}}
    found, section = catalyst_shapes.setting_value(body, ["aaaNetwork"])
    assert found == {"serverType": "AAA", "primaryServerIp": "192.0.2.1"}
    assert SECRET not in json.dumps(found)
    assert catalyst_shapes.inherited_from(section, "child") == ("p", "")
    assert catalyst_shapes.inherited_from(section, "p") is None


def test_setting_value_paths_and_unwrapped_body():
    body = {"dns": {"servers": ["192.0.2.1"]}}
    value_, _ = catalyst_shapes.setting_value(body, ["dns.dnsServers", "dns.servers"])
    assert value_ == ["192.0.2.1"]
    assert catalyst_shapes.setting_value({"response": {}}, ["dns.servers"]) == (None, None)
    assert catalyst_shapes.setting_value(None, ["x"]) == (None, None)


def test_inheritance_name_falls_back_to_site_list(make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.1.6")
    body = settings_for()["site_ntp_settings"]
    body["response"]["ntp"]["inheritedSiteId"] = "id-global"
    fleet.settings["id-f"]["site_ntp_settings"] = body
    result = audit(controller)
    assert cell(result, "id-f", "ntp.servers").inherited == "inherited from Global"


# --- report ----------------------------------------------------------------------


def test_workbook(tmp_path, make_fleet):
    fleet, controller = standard_fleet(make_fleet, "3.2.3")
    fleet.settings["id-c"]["site_time_zone_settings"] = {
        "response": {"timeZone": {"identifier": "=SUM(1)"}}
    }
    result = audit(controller, release="3.2.3")
    path = tmp_path / "out.xlsx"
    assert write_workbook(result, path) is True

    book = load_workbook(path)
    assert book.sheetnames == ["Summary", "Matrix", "Values", "Failures", "Rules"]

    matrix = list(book["Matrix"].iter_rows(values_only=True))
    header = matrix[0]
    assert header[0] == "Site"
    column = header.index("NTP: NTP servers")
    rows = {r[0]: r for r in matrix[1:]}
    assert rows["Global/site_a (baseline)"][column] == PASS
    assert rows["Global/site_c"][column] == FAIL
    assert len(matrix) == 1 + len(SITES)

    failures = list(book["Failures"].iter_rows(values_only=True))
    assert failures[0][:2] == ("Site", "Status")
    assert {(r[0], r[4]) for r in failures[1:]} == {
        ("Global/site_c", "ntp.servers"),
        ("Global/site_c", "telemetry.wired_data_collection"),
    }
    assert len(failure_rows(result)) == 2

    value_rows = list(book["Values"].iter_rows())
    header = [c.value for c in value_rows[0]]
    by_site = {r[0].value: r for r in value_rows[1:]}
    ntp = header.index("NTP: NTP servers")
    zone = header.index("Time zone: Time zone")
    assert by_site["Global/site_a/site_b/floor_1"][ntp].value == (
        "ntp1.example.com (inherited from site_a)"
    )
    formula_like = by_site["Global/site_c"][zone]
    assert formula_like.value == "=SUM(1)"
    assert formula_like.data_type == "s"

    summary = {}
    for label, number in book["Summary"].iter_rows(values_only=True):
        if not label:
            break
        summary[label] = number
    assert summary["Baseline site"] == "Global/site_a"
    assert summary["Release"] == "3.2.3"
    assert summary["FAIL"] == 2

    everything = " ".join(
        str(c) for sheet in book for row in sheet.iter_rows(values_only=True) for c in row
    )
    assert SECRET not in everything


# --- CLI -------------------------------------------------------------------------


@pytest.fixture
def cli(monkeypatch, make_fleet, tmp_path):
    def run(release, argv, controllers=None, tokens=None, **kwargs):
        fleet, controller = standard_fleet(make_fleet, release)
        selected = controllers or [controller]
        monkeypatch.setattr(config, "select_controllers", lambda **kw: selected)
        monkeypatch.setattr(site_audit, "get_token", tokens or (lambda c: "tok"))
        monkeypatch.chdir(tmp_path)
        return fleet, site_audit.main(list(argv))
    return run


@pytest.mark.parametrize("release", RELEASES)
def test_cli_exit_status_and_report(cli, tmp_path, capsys, release):
    fleet, code = cli(release, ["--baseline", "Global/site_a", "--delay", "0", "-o", "report"])
    out = capsys.readouterr().out
    assert code == 2
    assert f"Release {release}" in out
    assert "FAIL 2" in out
    assert "Global/site_c: ntp.servers: not set" in out
    assert "found false, expected true" in out
    assert (tmp_path / "report.xlsx").is_file()


def test_cli_clean_run_exits_zero(cli, make_fleet, tmp_path, capsys):
    fleet, code = cli(
        "3.1.6",
        ["--baseline", "Global/site_a", "--site", "Global/site_a/*", "--delay", "0", "-o", "ok"],
    )
    assert code == 0
    assert "FAIL 0" in capsys.readouterr().out


def test_cli_config_file_sets_baseline_sites_and_rules(cli, tmp_path, capsys):
    (tmp_path / "audit.json").write_text(json.dumps({
        "baseline": "Global/site_a",
        "sites": ["Global/site_c"],
        "rules": {"ntp.servers": "ignore", "telemetry.wired_data_collection": "ignore"},
        "delay": 0,
    }))
    fleet, code = cli("3.1.6", ["--config", "audit.json", "-o", "r"])
    assert code == 0
    assert "Sites audited: 2" in capsys.readouterr().out
    assert not [c for c in fleet.calls if "ntpSettings" in c[0]]


def test_cli_per_controller_config_baseline(cli, tmp_path, capsys):
    (tmp_path / "audit.json").write_text(json.dumps({
        "baseline": "Global/missing",
        "controllers": {"lab": {"baseline": "Global/site_a"}},
        "sites": ["Global/site_c"],
        "delay": 0,
    }))
    fleet, code = cli("3.1.6", ["--config", "audit.json", "-o", "r"])
    assert code == 2
    assert "baseline Global/site_a" in capsys.readouterr().out


def test_cli_requires_baseline(cli, capsys):
    fleet, code = cli("3.1.6", ["--delay", "0"])
    assert code == 1
    assert "baseline site is required" in capsys.readouterr().err
    assert fleet.settings_calls() == []


def test_cli_unknown_site_pattern(cli, capsys):
    fleet, code = cli("3.1.6", ["--baseline", "Global/site_a", "--site", "Global/nope"])
    assert code == 1
    assert "no site matches" in capsys.readouterr().err


def test_cli_login_failure_does_not_stop_other_controllers(cli, make_fleet, monkeypatch, tmp_path, capsys):
    other = controller_for("3.1.6", name="other")
    lab = controller_for("2.3.7.9", name="lab")

    def tokens(controller):
        if controller.name == "lab":
            raise Exception("login refused")
        return "tok"

    fleet, code = cli(
        "3.1.6",
        ["--baseline", "Global/site_a", "--delay", "0", "--all", "-o", "multi"],
        controllers=[lab, other],
        tokens=tokens,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "login refused" in captured.err
    assert (tmp_path / "other_multi.xlsx").is_file()
    assert not (tmp_path / "lab_multi.xlsx").exists()


def test_cli_bad_config_exits_before_login(cli, tmp_path, capsys):
    (tmp_path / "audit.json").write_text('{"rules": {"nope": "presence"}}')
    called = []
    fleet, code = cli("3.1.6", ["--config", "audit.json"], tokens=lambda c: called.append(c))
    assert code == 1
    assert called == []
    assert "unknown setting" in capsys.readouterr().err


def test_cli_list_settings(capsys):
    assert settings_audit.main(["--list-settings"]) == 0
    out = capsys.readouterr().out
    assert "ntp.servers" in out and "presence" in out
    assert "telemetry.wired_data_collection" in out and "match" in out


def test_site_audit_list_settings(capsys):
    assert site_audit.main(["--list-settings"]) == 0
    assert "ntp.servers" in capsys.readouterr().out


def test_entry_point_is_declared():
    text = open("pyproject.toml", encoding="utf-8").read()
    assert 'cct-settings-audit = "settings_audit:main"' in text
    for module in ("audit_compare", "audit_engine", "audit_report", "audit_rules", "settings_audit", "site_audit"):
        assert f'"{module}"' in text


def test_open_client_records_a_failed_login_on_the_entry():
    class Entry:
        note = ""
        release = ""

    def refuse(controller):
        raise Exception("Failed to obtain token: refused")

    entry = Entry()
    lines = []
    client, version = audit_engine.open_client(
        controller_for("3.1.6"), entry, login=refuse, delay=0, retries=0, timeout=5, log=lines.append,
    )
    assert client is None and version is None
    assert entry.note == "login failed: Failed to obtain token: refused"
    assert entry.release == ""
    assert lines[-1] == f"  lab: {entry.note}"


def test_open_client_sets_the_release_and_wires_the_refresh():
    class Entry:
        note = ""
        release = ""

    tokens = iter(["first", "second"])
    entry = Entry()
    client, version = audit_engine.open_client(
        controller_for("3.1.6"), entry, login=lambda c: next(tokens),
        delay=0, retries=1, timeout=5, log=lambda *_: None,
    )
    assert entry.release == "3.1.6 (override)"
    assert version.text == "3.1.6"
    assert client.token == "first"
    assert client.refresh() == "second"
