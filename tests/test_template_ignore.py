"""IP address masking in template content, and the console's explanation of the exit status."""

import json

import pytest
from openpyxl import load_workbook

import audit_console
import audit_rules
import audit_template_content as content
import audit_template_report as report
import audit_template_rules as rules
import settings_audit
from audit_helpers import DETAILS, FederationWorld, TemplateServer, body, controller_for
from audit_template_engine import DIFFERS, EXTRA, MISSING, SAME, run_template_audit

IP = rules.IP_PLACEHOLDER


# --- what is masked ---------------------------------------------------------------------


@pytest.mark.parametrize("text,expected", [
    ("ip address 10.1.1.1 255.255.255.0", f"ip address {IP} {IP}"),
    ("network 10.1.1.0 0.0.0.255 area 0", f"network {IP} {IP} area 0"),
    ("ip route 10.1.1.0/24 192.0.2.1", f"ip route {IP} {IP}"),
    ("snmp-server host 192.0.2.1 version 2c", f"snmp-server host {IP} version 2c"),
    ("server 192.0.2.1:443", f"server {IP}:443"),
    ("server 192.0.2.1:514 transport udp", f"server {IP}:514 transport udp"),
    ("ntp server 192.0.2.1.", f"ntp server {IP}."),
    ("ipv6 address 2001:db8::1/64", f"ipv6 address {IP}"),
    ("ipv6 route 2001:db8:0:1::/64 fe80::1", f"ipv6 route {IP} {IP}"),
    ("peer [2001:db8::1]:443", f"peer [{IP}]:443"),
    ("2001:0db8:0000:0000:0000:ff00:0042:8329", IP),
    ("ipv6 address ::1/128", f"ipv6 address {IP}"),
])
def test_addresses_are_masked(text, expected):
    assert rules.mask_ip_addresses(text) == expected


@pytest.mark.parametrize("text", [
    "boot system flash:cat9k_iosxe.17.9.4.SPA.bin",
    "version 17.9.4",
    "! tested with 1.2.3",
    "software version 17.9.4.1",
    "release 2.3.7.9",
    "! requires v2.3.7.9",
    "snmp-server location 1.3.6.1.4.1.9.9.13",
    "oid 1.3.6.1.4.1.9",
    "interface GigabitEthernet1/0/1",
    "interface TenGigabitEthernet1/1/1.100",
    "interface Vlan10",
    "switchport trunk allowed vlan 10,20,30-40",
    "channel-group 1 mode active",
    "mac address-table static aabb.ccdd.eeff vlan 10",
    "mac 00:1a:2b:3c:4d:5e",
    "clock 12:30:45",
    "port 8443",
    "ip address 999.1.1.1",
    "value 1.2.3.4.5",
    "$vlan and ${gateway}",
    "format a::b::c",
    "priority 100",
])
def test_other_dotted_and_numeric_tokens_are_left_alone(text):
    assert rules.mask_ip_addresses(text) == text


def test_ip_masking_can_be_turned_off_and_extra_patterns_added():
    off = rules.apply_ignore_overrides({"ip_addresses": False, "patterns": [r"vlan \d+"]})
    assert off.apply("ip address 10.1.1.1\nvlan 20") == "ip address 10.1.1.1\n" + rules.IGNORED_PLACEHOLDER
    assert rules.apply_ignore_overrides(None) is rules.DEFAULT_IGNORE
    assert rules.DEFAULT_IGNORE.apply("10.1.1.1") == IP
    anchored = rules.apply_ignore_overrides({"patterns": [r"^! generated .*$"]})
    assert anchored.apply("! generated 2026-01-01\nhostname x") == f"{rules.IGNORED_PLACEHOLDER}\nhostname x"


@pytest.mark.parametrize("value", [
    "yes", {"ip_addresses": "no"}, {"patterns": [1]}, {"patterns": [""]}, {"patterns": ["("]},
    {"unknown": True}, {"patterns": {"a": "b"}},
])
def test_invalid_ignore_settings_are_rejected(value):
    with pytest.raises(audit_rules.RulesError):
        rules.apply_ignore_overrides(value)


# --- comparison -------------------------------------------------------------------------


def detail(code, text, default="10"):
    return {
        "name": "Core", "language": "VELOCITY", "softwareType": "IOS-XE", "softwareVariant": "XE",
        "softwareVersion": "17.9", "composite": False, "version": "1",
        "deviceTypes": [{"productFamily": "Switches and Hubs", "productSeries": "Cat 9300"}],
        "templateContent": text,
        "templateParams": [{"parameterName": "gateway", "defaultValue": default}],
    }


def compare(left, right, ignore=rules.DEFAULT_IGNORE):
    base = content.parse_details(detail("ABCD", left[0], left[1]), "ABCD", ignore)
    other = content.parse_details(detail("EFGH", right[0], right[1]), "EFGH", ignore)
    return base, other, content.compare_content(base, other)[0]


def test_bodies_that_differ_only_in_addresses_are_the_same():
    base, other, differences = compare(
        ("hostname ABCD-sw1\nip address 10.1.1.1 255.255.255.0\nntp server 192.0.2.1\n", "10"),
        ("hostname EFGH-sw1\nip address 172.16.4.1 255.255.255.128\nntp server 198.51.100.7\n", "10"),
    )
    assert differences == []
    assert base.digest == other.digest


def test_a_real_difference_next_to_addresses_is_still_reported():
    _base, _other, differences = compare(
        ("ntp server 192.0.2.1\nlogging host 192.0.2.5\n", "10"),
        ("ntp server 198.51.100.1\nlogging buffered 4096\n", "10"),
    )
    (diff,) = differences
    assert diff.aspect == "body"
    assert f"-logging host {IP}" in diff.diff and "+logging buffered 4096" in diff.diff
    assert "192.0.2" not in diff.diff and "198.51.100" not in diff.diff


def test_versions_in_bodies_still_differ():
    _b, _o, differences = compare(("! tested 17.9.4\n", "10"), ("! tested 17.9.5\n", "10"))
    assert [d.aspect for d in differences] == ["body"]


def test_turning_ip_masking_off_compares_addresses_again():
    off = rules.apply_ignore_overrides({"ip_addresses": False})
    _b, _o, differences = compare(("ntp server 192.0.2.1\n", "10"), ("ntp server 192.0.2.2\n", "10"), off)
    assert [d.aspect for d in differences] == ["body"]


def test_default_values_that_are_addresses_ignore_address_only_differences():
    _b, _o, differences = compare(("x\n", "192.0.2.1"), ("x\n", "198.51.100.1"))
    assert differences == []
    _b, _o, differences = compare(("x\n", "192.0.2.1/24"), ("x\n", "198.51.100.1/24"))
    assert differences == []
    _b, _o, differences = compare(("x\n", "10"), ("x\n", "20"))
    assert [(d.aspect, d.severity) for d in differences] == [("default values", content.LOW)]
    _b, _o, differences = compare(("x\n", "192.0.2.1"), ("x\n", "gateway-name"))
    assert [d.aspect for d in differences] == ["default values"]


def test_extra_patterns_apply_to_bodies_and_defaults():
    ignore = rules.apply_ignore_overrides({"patterns": [r"loopback\d+"]})
    _b, _o, differences = compare(("interface loopback1\n", "loopback1"), ("interface loopback9\n", "loopback9"), ignore)
    assert differences == []


# --- audit and report -------------------------------------------------------------------


@pytest.fixture
def pair(monkeypatch):
    import requests
    from urllib.parse import urlparse

    servers = {code: TemplateServer("3.1.6", code) for code in ("ABCD", "EFGH")}
    controllers = {code: controller_for("3.1.6", name=code) for code in servers}
    monkeypatch.setattr(
        requests, "get", lambda url, **kw: servers[urlparse(url).hostname.split(".")[0].upper()].get(url, **kw)
    )
    return servers, controllers


def audit(pair, **kwargs):
    servers, controllers = pair
    return run_template_audit(
        controllers["ABCD"], [controllers["EFGH"]], {c: ["Project_A"] for c in controllers},
        rules.DEFAULT_NAMING_RULES, login=lambda c: "tok", delay=0, retries=0, log=lambda *_: None, **kwargs,
    )


def test_an_address_only_difference_is_not_a_finding_unless_masking_is_off(pair):
    servers, _ = pair
    servers["ABCD"].add("Core", body("ABCD", "ntp server 192.0.2.1\r\n"), params=(("gateway", "192.0.2.1"),))
    servers["EFGH"].add("Core", body("EFGH", "ntp server 198.51.100.9\r\n"), params=(("gateway", "198.51.100.9"),))
    result = audit(pair)
    assert result.problems() == [] and result.diffs == []
    assert result.cells[("core", "EFGH")].content == SAME
    assert not result.has_findings

    result = audit(pair, ignore=rules.apply_ignore_overrides({"ip_addresses": False}))
    assert result.cells[("core", "EFGH")].content == DIFFERS
    assert result.has_findings


def test_the_report_says_addresses_were_normalized(pair, tmp_path):
    servers, _ = pair
    servers["ABCD"].add("Core")
    servers["EFGH"].add("Core")
    result = audit(pair, ignore=rules.apply_ignore_overrides({"patterns": ["abc"]}))
    path = tmp_path / "r.xlsx"
    assert report.write_template_workbook(result, path)
    book = load_workbook(path)
    summary = {row[0]: row[1] for row in book["Summary"].iter_rows(values_only=True) if row[0]}
    assert "IP addresses" in summary["Content normalization"] and "<IP>" in summary["Content normalization"]
    assert "1 extra pattern(s)" in summary["Content normalization"]
    rule_rows = [row for row in book["Rules"].iter_rows(values_only=True)]
    assert ("content: ip_addresses", rule_rows[2][1], "on") == tuple(rule_rows[2])[0:1] + (rule_rows[2][1], rule_rows[2][2])
    assert any(row[0] == "content: pattern" and row[2] == "abc" for row in rule_rows)

    off = audit(pair, ignore=rules.apply_ignore_overrides({"ip_addresses": False}))
    assert report.write_template_workbook(off, path)
    summary = {row[0]: row[1] for row in load_workbook(path)["Summary"].iter_rows(values_only=True) if row[0]}
    assert "compared as written" in summary["Content normalization"]


# --- missing and extra templates are findings, never content-compared ---------------------


def test_missing_and_extra_templates_are_findings_and_never_content_diffed(pair):
    servers, _ = pair
    servers["ABCD"].add("Shared")
    only_base = servers["ABCD"].add("Only-On-Baseline", body("ABCD", "x\r\n"))
    servers["EFGH"].add("Shared")
    only_peer = servers["EFGH"].add("Only-On-Peer", body("EFGH", "y\r\n"))
    result = audit(pair)

    assert sorted((f.kind, f.severity, f.key) for f in result.problems()) == [
        ("extra", "FAIL", "Only-On-Peer"), ("missing", "FAIL", "Only-On-Baseline"),
    ]
    assert result.has_findings
    assert result.cells[("only-on-baseline", "EFGH")].status == MISSING
    assert result.cells[("only-on-peer", "EFGH")].status == EXTRA
    for key in ("only-on-baseline", "only-on-peer"):
        assert result.cells[(key, "EFGH")].content == ""
    assert result.diffs == []
    assert result.counts()["matched"] == 1
    read_ids = {path[len(DETAILS):] for server in servers.values() for path, _ in server.calls
                if path.startswith(DETAILS)}
    assert only_base not in read_ids and only_peer not in read_ids


# --- the console explains the exit status -----------------------------------------------


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    return FederationWorld(monkeypatch, tmp_path)


def run(fleet, *extra):
    return settings_audit.main(
        ["--templates-only", "--baseline-controller", "ABCD", "--all", "-o", fleet.out(), *extra]
    )


def test_the_status_is_explained_by_category(fleet, capsys):
    a = fleet.add("ABCD")
    b = fleet.add("EFGH")
    for server, code in ((a, "ABCD"), (b, "EFGH")):
        server.add("Shared", body(code))
    a.add("Only-On-Baseline")
    b.add("Only-On-Peer")
    assert run(fleet) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2] == (
        "Findings: naming findings 0, missing templates 1, extra templates 1, content diffs 0, errors 0"
    )
    assert lines[-1] == (
        "Audit complete: 2 findings reported (see the Failures sheet of the report). Exit status 0."
    )
    assert run(fleet, "--fail-on-findings") == 2
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "Exit status 2: findings reported (see the Failures sheet of the report)"


def test_masked_differences_are_no_findings_and_content_differences_are(fleet, capsys):
    a = fleet.add("ABCD")
    b = fleet.add("EFGH")
    a.add("Shared", body("ABCD", "ntp server 192.0.2.1\r\n"))
    b.add("Shared", body("EFGH", "ntp server 198.51.100.1\r\n"))
    assert run(fleet) == 0
    out = capsys.readouterr().out
    assert "Compared after masking: site code, IP addresses" in out
    assert "template content compared after masking: site code, IP addresses" in out
    assert out.splitlines()[-1] == "Audit complete: no findings. Exit status 0."
    assert run(fleet, "--strict") == 0
    assert capsys.readouterr().out.splitlines()[-1] == "Exit status 0: no findings"

    b.templates[next(iter(b.templates))]["templateContent"] = body("EFGH", "ntp server time.example.test\r\n")
    assert run(fleet) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "content diffs 1" in lines[-2] and lines[-1].startswith("Audit complete: 1 finding reported")
    assert run(fleet, "--fail-on-findings") == 2
    assert capsys.readouterr().out.splitlines()[-1].startswith("Exit status 2: findings reported")


def test_the_config_file_turns_ip_masking_off(fleet, capsys):
    a = fleet.add("ABCD")
    b = fleet.add("EFGH")
    a.add("Shared", body("ABCD", "ntp server 192.0.2.1\r\n"))
    b.add("Shared", body("EFGH", "ntp server 198.51.100.1\r\n"))
    cfg = fleet.tmp_path / "audit.json"
    cfg.write_text(json.dumps({"template_ignore": {"ip_addresses": False}}))
    assert run(fleet, "--config", str(cfg)) == 0
    out = capsys.readouterr().out
    assert "IP addresses (off)" in out and "content diffs 1" in out


def test_a_bad_ignore_setting_is_a_usage_error_with_exit_status_one(fleet, capsys):
    fleet.add("ABCD")
    fleet.add("EFGH")
    cfg = fleet.tmp_path / "audit.json"
    cfg.write_text(json.dumps({"template_ignore": {"patterns": ["("]}}))
    assert run(fleet, "--config", str(cfg)) == 1
    err = capsys.readouterr().err
    assert "template_ignore pattern" in err
    assert err.splitlines()[-1] == "Exit status 1: could not run"


def test_status_lines():
    assert audit_console.exit_line(0) == "Audit complete: no findings. Exit status 0."
    assert audit_console.exit_line(0, strict=True) == "Exit status 0: no findings"
    assert audit_console.exit_line(0, "the Failures sheet", findings=1, errors=2) == (
        "Audit complete: 1 finding and 2 errors reported (see the Failures sheet). Exit status 0."
    )
    assert audit_console.exit_line(0, "the Failures sheet", errors=1) == (
        "Audit complete: 1 error reported (see the Failures sheet). Exit status 0."
    )
    assert audit_console.exit_line(1) == "Exit status 1: could not run"
    assert audit_console.exit_line(2, "the Failures sheet").startswith("Exit status 2: findings reported (see the Failures")
